"""AI 비서실 릴레이 서버 (Private · FastAPI + Uvicorn).

인증 두 갈래:
  - 대시보드: POST /api/auth/google 로 Google ID 토큰을 세션 토큰(24시간 HMAC)으로 바꿔 Bearer로 쓴다.
  - 뮤즈·피클: X-API-Key 헤더에 RELAY_SHARED_KEY.
"""

from __future__ import annotations

import hmac
import logging
from datetime import datetime, timezone
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, model_validator

from . import auth, meeting
from .config import Settings, load_settings
from .ratelimit import RateLimiter
from .store import (
    MUSE_SOURCES,
    SOURCE_AGENT_ROOM,
    SOURCE_PICKLE,
    SOURCE_WEB,
    Store,
)

logger = logging.getLogger("ai_office_relay")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def server_time() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# --------------------------------------------------------------------- 모델
class GoogleLoginRequest(BaseModel):
    id_token: str = Field(..., min_length=10, max_length=8192)


class SendRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    target: Literal["muse", "pickle"] = "muse"
    meeting_turns: int = Field(meeting.DEFAULT_TURNS, ge=meeting.MIN_TURNS, le=meeting.MAX_TURNS)
    topic: str | None = Field(None, max_length=200)

    @model_validator(mode="after")
    def _strip(self):
        self.message = self.message.strip()
        if self.topic is not None:
            self.topic = self.topic.strip() or None
        if not self.message:
            raise ValueError("message가 비어 있습니다.")
        return self


class ReplyRequest(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    reply: str = Field(..., min_length=1, max_length=8000)

    @model_validator(mode="after")
    def _strip(self):
        self.reply = self.reply.strip()
        if not self.reply:
            raise ValueError("reply가 비어 있습니다.")
        return self


class AckRequest(BaseModel):
    id: str | None = Field(None, max_length=64)
    ids: list[str] | None = Field(None, max_length=100)

    @model_validator(mode="after")
    def _need_target(self):
        if not self.id and not self.ids:
            raise ValueError("id 또는 ids가 필요합니다.")
        return self


# --------------------------------------------------------------------- 앱
def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or load_settings()
    app = FastAPI(title="AI Office Relay", version="1.0.0", docs_url=None, redoc_url=None)
    app.state.settings = cfg
    app.state.store = Store(cfg.state_path, cfg.max_items)
    app.state.limiter = RateLimiter(cfg.rate_limit_per_minute)

    for warning in cfg.warnings:
        logger.warning(warning)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(cfg.allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key"],
        expose_headers=["Retry-After"],
        max_age=600,
    )

    # ----------------------------------------------------------------- 인증
    def _client_ip(request: Request) -> str:
        if cfg.trust_proxy_header:
            forwarded = request.headers.get("x-forwarded-for", "")
            if forwarded:
                return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def _apply_limit(identity: str) -> None:
        allowed, retry_after = app.state.limiter.check(identity)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail=f"요청이 너무 많습니다. {retry_after}초 뒤에 다시 시도해 주세요.",
                headers={"Retry-After": str(retry_after)},
            )

    def require_identity(
        request: Request,
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
        authorization: str | None = Header(default=None),
    ) -> dict:
        if x_api_key:
            if cfg.relay_shared_key and hmac.compare_digest(x_api_key, cfg.relay_shared_key):
                _apply_limit("api-key")
                return {"kind": "api-key", "email": None}
            raise HTTPException(status_code=401, detail="X-API-Key가 올바르지 않습니다.")
        if authorization and authorization.lower().startswith("bearer "):
            email = auth.verify_session(authorization[7:].strip(), cfg.session_secret)
            if not email:
                raise HTTPException(status_code=401, detail="세션이 만료되었습니다. 다시 로그인해 주세요.")
            _apply_limit(f"user:{email}")
            return {"kind": "user", "email": email}
        raise HTTPException(status_code=401, detail="인증이 필요합니다. (Bearer 세션 토큰 또는 X-API-Key)")

    def _sources(source: list[str] | None) -> tuple[str, ...] | None:
        if not source:
            return None
        cleaned = {s.strip().lower() for s in source if s.strip()}
        unknown = cleaned - {SOURCE_WEB, SOURCE_AGENT_ROOM, SOURCE_PICKLE}
        if unknown:
            raise HTTPException(status_code=422, detail=f"알 수 없는 source: {sorted(unknown)}")
        return tuple(cleaned)

    # ------------------------------------------------------------ 기본 경로
    @app.get("/healthz")
    def healthz():
        return {
            "ok": True,
            "service": "ai-office-relay",
            "time": server_time(),
            "shared_key_configured": cfg.shared_key_configured,
            "google_client_configured": bool(cfg.google_client_id),
            "allowed_emails_count": len(cfg.allowed_emails),
        }

    @app.get("/")
    def root():
        return {"ok": True, "service": "ai-office-relay", "docs": "see README"}

    # ---------------------------------------------------------------- 로그인
    @app.post("/api/auth/google")
    def google_login(body: GoogleLoginRequest, request: Request):
        _apply_limit(f"login:{_client_ip(request)}")
        try:
            claims = auth.verify_google_id_token(body.id_token, cfg.google_client_id)
            email = auth.validate_claims(claims)
        except auth.GoogleAuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

        if not cfg.allowed_emails:
            raise HTTPException(status_code=403, detail="서버에 ALLOWED_EMAILS가 설정되어 있지 않습니다.")
        if email not in cfg.allowed_emails:
            logger.info("login denied for %s", email)
            raise HTTPException(status_code=403, detail=f"허용되지 않은 계정입니다: {email}")

        token, expires_at = auth.issue_session(email, cfg.session_secret, cfg.session_ttl_seconds)
        logger.info("login ok for %s", email)
        return {
            "ok": True,
            "token": token,
            "token_type": "Bearer",
            "expires_at": datetime.fromtimestamp(expires_at, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "expires_in": cfg.session_ttl_seconds,
            "email": email,
        }

    # ------------------------------------------------------------ 지시 보내기
    @app.post("/api/muse-chat/send")
    def send(body: SendRequest, identity: dict = Depends(require_identity)):
        store: Store = app.state.store
        max_turns = int(body.meeting_turns)
        is_meeting = max_turns >= 2
        topic = (body.topic or body.message.splitlines()[0])[:120]
        origin = "user" if identity["kind"] == "user" else "muse"

        if is_meeting:
            # 회의 첫 턴은 메타 뮤즈(agent-room)가 시작한다.
            source = SOURCE_AGENT_ROOM
            meeting_id: str | None = meeting.new_id()
            message = meeting.first_message(topic, body.message, max_turns)
        else:
            source = SOURCE_WEB if body.target == "muse" else SOURCE_PICKLE
            meeting_id = None
            message = body.message

        item = meeting.build_item(
            message=message,
            source=source,
            origin=origin,
            meeting_id=meeting_id,
            topic=topic,
            turn_index=1,
            max_turns=max_turns,
        )
        item["created_by"] = identity.get("email") or "agent"
        stored = store.add(item)
        return {"ok": True, "item": stored, "meeting": is_meeting}

    # --------------------------------------------------------- 뮤즈 60초 폴링
    @app.get("/api/muse-chat/signal")
    def signal(source: list[str] | None = Query(default=None), identity: dict = Depends(require_identity)):
        store: Store = app.state.store
        pending = store.pending(_sources(source))
        oldest = pending[0] if pending else None
        return {
            "ok": True,
            "has_pending": bool(pending),
            "pending_count": len(pending),
            "oldest_pending": {"id": oldest["id"], "created_at": oldest["created_at"]} if oldest else None,
            "counts": store.counts(),
            "server_time": server_time(),
        }

    @app.get("/api/muse-chat/pending")
    def pending(
        source: list[str] | None = Query(default=None),
        limit: int = Query(20, ge=1, le=100),
        identity: dict = Depends(require_identity),
    ):
        store: Store = app.state.store
        items = store.pending(_sources(source))[:limit]
        return {"ok": True, "count": len(items), "items": items, "server_time": server_time()}

    @app.post("/api/muse-chat/reply")
    def reply(body: ReplyRequest, identity: dict = Depends(require_identity)):
        store: Store = app.state.store
        item, changed = store.complete(body.id, body.reply)
        if item is None:
            raise HTTPException(status_code=404, detail="해당 id의 항목이 없습니다.")

        if not changed:
            # 무한루프 방지 2: 같은 reply를 다시 보내도 다음 턴을 만들지 않는다.
            return {
                "ok": True,
                "idempotent": True,
                "item": item,
                "next": None,
                "meeting": {"meeting_id": item.get("meeting_id"), "turn_index": item.get("turn_index"),
                            "max_turns": item.get("max_turns"), "turns_left": item.get("turns_left")},
            }

        next_item = meeting.create_next_turn(store, item)
        logger.info(
            "reply %s from %s; next=%s", item["id"], identity["kind"], next_item["id"] if next_item else None
        )
        return {
            "ok": True,
            "idempotent": False,
            "item": item,
            "next": next_item,
            "meeting": {
                "meeting_id": item.get("meeting_id"),
                "turn_index": item.get("turn_index"),
                "max_turns": item.get("max_turns"),
                "turns_left": item.get("turns_left"),
                "finished": next_item is None,
            },
        }

    @app.get("/api/muse-chat/replies")
    def replies(
        since: str | None = Query(default=None, max_length=40),
        limit: int = Query(50, ge=1, le=200),
        identity: dict = Depends(require_identity),
    ):
        store: Store = app.state.store
        items = store.done_replies(since=since, limit=limit)
        return {"ok": True, "count": len(items), "items": items, "server_time": server_time()}

    @app.post("/api/muse-chat/ack")
    def ack(body: AckRequest, identity: dict = Depends(require_identity)):
        store: Store = app.state.store
        targets = list(body.ids or [])
        if body.id:
            targets.append(body.id)
        acked, missing = [], []
        for item_id in dict.fromkeys(targets):
            updated = store.ack(item_id)
            (acked.append(updated["id"]) if updated else missing.append(item_id))
        if missing and not acked:
            raise HTTPException(status_code=404, detail=f"해당 id의 항목이 없습니다: {missing}")
        return {"ok": True, "acked": acked, "missing": missing}

    # --------------------------------------------------- 에이전트 채팅방 피드
    @app.get("/api/agent-chat/feed")
    def feed(
        limit: int = Query(200, ge=1, le=500),
        since: str | None = Query(default=None, max_length=40),
        identity: dict = Depends(require_identity),
    ):
        store: Store = app.state.store
        items = store.feed(limit)
        if since:
            items = [i for i in items if i.get("created_at", "") > since]
        return {
            "ok": True,
            "count": len(items),
            "items": items,
            "counts": store.counts(),
            "server_time": server_time(),
        }

    return app


app = create_app()
