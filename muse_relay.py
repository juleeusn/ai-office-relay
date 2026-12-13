#!/usr/bin/env python3
"""뮤즈(그리고 피클 확인용) 릴레이 헬퍼.

키는 환경변수 RELAY_SHARED_KEY 에서만 읽고, 주소는 RELAY_URL 에서 읽는다.
표준 라이브러리만 써서 서버·뮤즈 어느 쪽에서도 바로 쓸 수 있다.

    export RELAY_URL="https://ai-office-relay.onrender.com"
    export RELAY_SHARED_KEY="(금고 값, 화면에 출력하지 않는다)"

    python3 muse_relay.py signal
    python3 muse_relay.py pending
    python3 muse_relay.py reply --id 1a2b3c --text "답변 본문"
    python3 muse_relay.py feed --limit 50
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

MUSE_SOURCES = ("web", "agent-room")
DEFAULT_TIMEOUT = 25


class RelayError(RuntimeError):
    pass


def base_url() -> str:
    url = (os.environ.get("RELAY_URL") or "").strip().rstrip("/")
    if not url:
        raise RelayError("RELAY_URL 환경변수가 비어 있습니다.")
    return url


def shared_key() -> str:
    key = os.environ.get("RELAY_SHARED_KEY") or ""
    if not key.strip():
        raise RelayError("RELAY_SHARED_KEY 환경변수가 비어 있습니다. 금고 값을 환경변수로만 넣으세요.")
    return key


def _request(method: str, path: str, payload: dict | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict:
    url = f"{base_url()}{path}"
    data = None
    headers = {"X-API-Key": shared_key(), "Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RelayError(f"HTTP {exc.code} {method} {path}: {body[:400]}") from exc
    except urllib.error.URLError as exc:
        raise RelayError(f"연결 실패 {method} {path}: {exc.reason}") from exc


def _query(sources: tuple[str, ...] | None, extra: dict | None = None) -> str:
    from urllib.parse import urlencode

    params: list[tuple[str, str]] = []
    for source in sources or ():
        params.append(("source", source))
    for key, value in (extra or {}).items():
        params.append((key, str(value)))
    return f"?{urlencode(params)}" if params else ""


def signal(sources: tuple[str, ...] | None = None) -> dict:
    """has_pending 이 참일 때만 pending 을 부르면 된다(60초 폴링용)."""
    return _request("GET", f"/api/muse-chat/signal{_query(sources)}")


def pending(sources: tuple[str, ...] | None = MUSE_SOURCES, limit: int = 20) -> list[dict]:
    """뮤즈가 답할 항목(source=web·agent-room)을 돌려준다."""
    data = _request("GET", f"/api/muse-chat/pending{_query(sources, {'limit': limit})}")
    return data.get("items", [])


def reply(item_id: str, text: str) -> dict:
    return _request("POST", "/api/muse-chat/reply", {"id": item_id, "reply": text})


def replies(since: str | None = None, limit: int = 50) -> list[dict]:
    extra = {"limit": limit}
    if since:
        extra["since"] = since
    return _request("GET", f"/api/muse-chat/replies{_query(None, extra)}").get("items", [])


def feed(limit: int = 200) -> list[dict]:
    return _request("GET", f"/api/agent-chat/feed{_query(None, {'limit': limit})}").get("items", [])


def ack(ids: list[str]) -> dict:
    return _request("POST", "/api/muse-chat/ack", {"ids": ids})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI 비서실 릴레이 헬퍼")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("signal")
    p_pending = sub.add_parser("pending")
    p_pending.add_argument("--limit", type=int, default=20)
    p_reply = sub.add_parser("reply")
    p_reply.add_argument("--id", required=True)
    p_reply.add_argument("--text", required=True)
    p_feed = sub.add_parser("feed")
    p_feed.add_argument("--limit", type=int, default=50)
    p_ack = sub.add_parser("ack")
    p_ack.add_argument("--id", action="append", required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "signal":
            result = signal()
        elif args.command == "pending":
            result = {"items": pending(limit=args.limit)}
        elif args.command == "reply":
            result = reply(args.id, args.text)
        elif args.command == "feed":
            result = {"items": feed(limit=args.limit)}
        else:
            result = ack(args.id)
    except RelayError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
