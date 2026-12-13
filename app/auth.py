"""Google ID 토큰 검증과 24시간 HMAC 세션 토큰."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time


class GoogleAuthError(Exception):
    """Google ID 토큰이 유효하지 않을 때."""


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _sign(secret: str, payload: bytes) -> bytes:
    return hmac.new(secret.encode("utf-8"), b"ai-office-session-v1\x00" + payload, hashlib.sha256).digest()


def issue_session(email: str, secret: str, ttl_seconds: int = 86400, now: int | None = None) -> tuple[str, int]:
    """세션 토큰과 만료 시각(epoch seconds)을 돌려준다."""
    issued = int(now if now is not None else time.time())
    expires = issued + int(ttl_seconds)
    payload = json.dumps(
        {"sub": email, "iat": issued, "exp": expires}, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    token = f"v1.{_b64e(payload)}.{_b64e(_sign(secret, payload))}"
    return token, expires


def verify_session(token: str, secret: str, now: int | None = None) -> str | None:
    """유효하면 이메일을, 아니면 None을 돌려준다."""
    if not token or not secret:
        return None
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != "v1":
        return None
    try:
        payload = _b64d(parts[1])
        signature = _b64d(parts[2])
    except (ValueError, base64.binascii.Error):
        return None
    if not hmac.compare_digest(signature, _sign(secret, payload)):
        return None
    try:
        claims = json.loads(payload)
        expires = int(claims["exp"])
        email = str(claims["sub"])
    except (ValueError, KeyError, TypeError):
        return None
    if int(now if now is not None else time.time()) >= expires:
        return None
    if not email:
        return None
    return email


def validate_claims(claims: dict) -> str:
    """검증된 클레임에서 이메일을 확인하고 돌려준다. 없거나 미인증이면 GoogleAuthError."""
    email = str((claims or {}).get("email", "")).strip().lower()
    if not email:
        raise GoogleAuthError("ID 토큰에 이메일이 없습니다.")
    if not (claims or {}).get("email_verified", False):
        raise GoogleAuthError("이메일이 인증되지 않은 계정입니다.")
    return email


def verify_google_id_token(id_token: str, client_id: str) -> dict:
    """Google이 서명한 ID 토큰을 검증하고 클레임을 돌려준다.

    실패하면 GoogleAuthError를 올린다. 테스트에서는 이 함수를 바꿔 끼운다.
    """
    if not client_id:
        raise GoogleAuthError("GOOGLE_CLIENT_ID가 서버에 설정되어 있지 않습니다.")
    if not id_token:
        raise GoogleAuthError("id_token이 비어 있습니다.")
    try:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token as google_id_token
    except ImportError as exc:  # pragma: no cover - 의존성 누락 시
        raise GoogleAuthError("google-auth 패키지가 설치되어 있지 않습니다.") from exc

    try:
        claims = google_id_token.verify_oauth2_token(
            id_token, google_requests.Request(), client_id, clock_skew_in_seconds=10
        )
    except Exception as exc:  # google.auth가 올리는 모든 예외를 401로 바꾼다.
        raise GoogleAuthError(f"Google ID 토큰 검증 실패: {exc}") from exc

    validate_claims(claims)
    return claims
