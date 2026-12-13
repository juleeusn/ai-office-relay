"""muse_relay.py 헬퍼 테스트 (실제 HTTP 대신 _request 를 바꿔 끼운다)."""

import json

import pytest

import muse_relay


@pytest.fixture(autouse=True)
def relay_env(monkeypatch):
    monkeypatch.setenv("RELAY_URL", "https://relay.example.test/")
    monkeypatch.setenv("RELAY_SHARED_KEY", "unit-test-key-0123456789abcdef")
    yield


def test_base_url_strips_trailing_slash(relay_env):
    assert muse_relay.base_url() == "https://relay.example.test"


def test_missing_key_raises(monkeypatch):
    monkeypatch.delenv("RELAY_SHARED_KEY", raising=False)
    with pytest.raises(muse_relay.RelayError):
        muse_relay.shared_key()


def test_missing_url_raises(monkeypatch):
    monkeypatch.delenv("RELAY_URL", raising=False)
    with pytest.raises(muse_relay.RelayError):
        muse_relay.base_url()


def test_pending_asks_only_for_muse_sources(monkeypatch):
    calls = []

    def fake_request(method, path, payload=None, timeout=25):
        calls.append((method, path, payload))
        return {"ok": True, "items": [{"id": "a"}]}

    monkeypatch.setattr(muse_relay, "_request", fake_request)
    items = muse_relay.pending()
    assert items == [{"id": "a"}]
    method, path, payload = calls[0]
    assert method == "GET"
    assert path.startswith("/api/muse-chat/pending?")
    assert "source=web" in path and "source=agent-room" in path
    assert "limit=20" in path
    assert payload is None


def test_pickle_side_can_ask_for_its_own_queue(monkeypatch):
    seen = {}

    def fake_request(method, path, payload=None, timeout=25):
        seen.setdefault("path", path)
        return {"ok": True, "items": []}

    monkeypatch.setattr(muse_relay, "_request", fake_request)
    muse_relay.pending(sources=("pickle",), limit=5)
    assert "source=pickle" in seen["path"]
    assert "limit=5" in seen["path"]


def test_reply_posts_id_and_text(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        muse_relay, "_request", lambda method, path, payload=None, timeout=25: seen.update(method=method, path=path, payload=payload) or {"ok": True}
    )
    muse_relay.reply("abc123", "답변입니다")
    assert seen["method"] == "POST"
    assert seen["path"] == "/api/muse-chat/reply"
    assert seen["payload"] == {"id": "abc123", "reply": "답변입니다"}


def test_signal_and_feed_paths(monkeypatch):
    paths = []

    def fake_request(method, path, payload=None, timeout=25):
        paths.append(path)
        return {"ok": True, "items": [], "has_pending": False}

    monkeypatch.setattr(muse_relay, "_request", fake_request)
    assert muse_relay.signal()["has_pending"] is False
    muse_relay.feed(limit=7)
    assert paths == ["/api/muse-chat/signal", "/api/agent-chat/feed?limit=7"]


def test_cli_reply_prints_json(monkeypatch, capsys):
    monkeypatch.setattr(muse_relay, "_request", lambda *a, **k: {"ok": True, "item": {"id": "abc123"}})
    assert muse_relay.main(["reply", "--id", "abc123", "--text", "답"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["item"]["id"] == "abc123"
