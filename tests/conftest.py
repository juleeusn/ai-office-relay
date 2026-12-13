import pytest
from fastapi.testclient import TestClient

from app import auth
from app.config import load_settings
from app.main import create_app
from app.store import Store

KEY = "test-shared-key-0123456789abcdefghij"
EMAIL = "jaeung@example.com"
SECOND = "second@example.com"
ORIGIN = "https://johnlee-usfk.github.io"


def build_app(monkeypatch, tmp_path, **env):
    base = {
        "RELAY_SHARED_KEY": KEY,
        "SESSION_SECRET": "test-session-secret-value-32chars",
        "GOOGLE_CLIENT_ID": "test-client.apps.googleusercontent.com",
        "ALLOWED_EMAILS": f"{EMAIL},{SECOND}",
        "ALLOWED_ORIGINS": ORIGIN,
        "STATE_PATH": str(tmp_path / "state.json"),
        "RATE_LIMIT_PER_MINUTE": "500",
    }
    base.update(env)
    for name, value in base.items():
        monkeypatch.setenv(name, str(value))
    return create_app(load_settings())


@pytest.fixture
def app(monkeypatch, tmp_path):
    return build_app(monkeypatch, tmp_path)


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def api_headers():
    return {"X-API-Key": KEY}


@pytest.fixture
def fake_google(monkeypatch):
    """Google 검증을 대체한다. 인자 없이 부르면 허용된 계정으로 로그인된다."""

    def install(email=EMAIL, verified=True, raises=False):
        def _verify(id_token, client_id):
            if raises:
                raise auth.GoogleAuthError("Google ID 토큰 검증 실패(테스트)")
            return {"email": email, "email_verified": verified, "sub": "google-sub-123"}

        monkeypatch.setattr("app.auth.verify_google_id_token", _verify)

    return install


@pytest.fixture
def session_headers(client, fake_google):
    fake_google()

    def _login():
        response = client.post("/api/auth/google", json={"id_token": "good-token-value"})
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['token']}"}

    return _login


def send(client, headers, **body):
    payload = {"message": "테스트 지시", **body}
    return client.post("/api/muse-chat/send", json=payload, headers=headers)
