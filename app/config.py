"""환경변수만으로 설정을 읽는다. 키·이메일·클라이언트 ID는 코드에 두지 않는다."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field

DEFAULT_STATE_PATH = "/tmp/ai-office-relay/state.json"


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _csv(name: str) -> frozenset[str]:
    raw = _env(name)
    if not raw:
        return frozenset()
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    relay_shared_key: str
    google_client_id: str
    session_secret: str
    allowed_emails: frozenset[str]
    allowed_origins: tuple[str, ...]
    state_path: str
    max_items: int
    rate_limit_per_minute: int
    session_ttl_seconds: int
    trust_proxy_header: bool = False
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def shared_key_configured(self) -> bool:
        return bool(self.relay_shared_key)


def load_settings() -> Settings:
    relay_shared_key = _env("RELAY_SHARED_KEY")
    session_secret = _env("SESSION_SECRET") or relay_shared_key
    allowed_origins_raw = _env("ALLOWED_ORIGINS")
    if allowed_origins_raw:
        origins = tuple(o.strip().rstrip("/") for o in allowed_origins_raw.split(",") if o.strip())
    else:
        # GitHub Pages(https://<user>.github.io)는 출처가 미리 알려지지 않으므로 기본은 전체 허용.
        # 쿠키를 쓰지 않고 Bearer 토큰만 쓰므로 '*' 허용이 세션을 자동으로 열어 주지는 않는다.
        origins = ("*",)

    warnings: list[str] = []
    if not relay_shared_key:
        warnings.append("RELAY_SHARED_KEY가 없습니다. X-API-Key 인증이 비활성화됩니다.")
    if not _env("GOOGLE_CLIENT_ID"):
        warnings.append("GOOGLE_CLIENT_ID가 없습니다. Google 로그인을 검증할 수 없습니다.")
    if not _csv("ALLOWED_EMAILS"):
        warnings.append("ALLOWED_EMAILS가 비어 있습니다. 모든 로그인이 403으로 거부됩니다.")

    session_ttl_hours = _int("SESSION_TTL_HOURS", 24)

    return Settings(
        relay_shared_key=relay_shared_key,
        google_client_id=_env("GOOGLE_CLIENT_ID"),
        # 세션 서명 키는 SESSION_SECRET 우선, 없으면 공용 키에서 파생한다(둘 다 환경변수에서만 온다).
        session_secret=session_secret or secrets.token_urlsafe(32),
        allowed_emails=_csv("ALLOWED_EMAILS"),
        allowed_origins=origins,
        state_path=_env("STATE_PATH") or DEFAULT_STATE_PATH,
        max_items=max(10, _int("MAX_ITEMS", 100)),
        rate_limit_per_minute=max(1, _int("RATE_LIMIT_PER_MINUTE", 120)),
        session_ttl_seconds=max(60, session_ttl_hours * 3600),
        trust_proxy_header=_env("TRUST_PROXY_HEADER").lower() in ("1", "true", "yes"),
        warnings=tuple(warnings),
    )
