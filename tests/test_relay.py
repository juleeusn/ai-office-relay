import json
import os

import pytest
from fastapi.testclient import TestClient

from app import auth, meeting
from app.config import load_settings
from app.main import create_app
from app.store import Store

from .conftest import EMAIL, KEY, ORIGIN, SECOND, build_app, send

ITEM_FIELDS = {
    "id",
    "message",
    "source",
    "status",
    "reply",
    "created_at",
    "replied_at",
    "acked",
    "meeting_id",
    "topic",
    "turn_index",
    "max_turns",
    "turns_left",
}


# ------------------------------------------------------------------ 기본·인증
def test_healthz_opens_without_auth(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["shared_key_configured"] is True
    assert body["allowed_emails_count"] == 2


def test_endpoints_require_auth(client):
    assert client.get("/api/agent-chat/feed").status_code == 401
    assert client.get("/api/muse-chat/signal").status_code == 401
    assert client.post("/api/muse-chat/send", json={"message": "x"}).status_code == 401
    assert client.get("/api/agent-chat/feed", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/api/agent-chat/feed", headers={"Authorization": "Bearer nonsense"}).status_code == 401


def test_google_login_issues_24h_session(client, fake_google):
    fake_google()
    response = client.post("/api/auth/google", json={"id_token": "good-token-value"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["email"] == EMAIL
    assert body["expires_in"] == 24 * 3600
    assert body["token"].startswith("v1.")

    feed = client.get("/api/agent-chat/feed", headers={"Authorization": f"Bearer {body['token']}"})
    assert feed.status_code == 200


def test_login_rejects_email_outside_allowlist(client, fake_google):
    fake_google(email="intruder@example.com")
    response = client.post("/api/auth/google", json={"id_token": "good-token-value"})
    assert response.status_code == 403
    assert "intruder@example.com" in response.json()["detail"]


def test_login_rejects_unverified_email(client, fake_google):
    fake_google(verified=False)
    assert client.post("/api/auth/google", json={"id_token": "good-token-value"}).status_code == 401


def test_login_rejects_bad_google_token(client, fake_google):
    fake_google(raises=True)
    response = client.post("/api/auth/google", json={"id_token": "bad-token-value"})
    assert response.status_code == 401


def test_login_rejected_when_allowlist_missing(monkeypatch, tmp_path):
    app = build_app(monkeypatch, tmp_path, ALLOWED_EMAILS="")
    with TestClient(app) as client:
        monkeypatch.setattr("app.auth.verify_google_id_token", lambda t, c: {"email": EMAIL, "email_verified": True})
        response = client.post("/api/auth/google", json={"id_token": "good-token-value"})
    assert response.status_code == 403
    assert "ALLOWED_EMAILS" in response.json()["detail"]


def test_session_expiry_and_tampering(client):
    app_settings = client.app.state.settings
    expired, _ = auth.issue_session(EMAIL, app_settings.session_secret, ttl_seconds=-60)
    valid, _ = auth.issue_session(EMAIL, app_settings.session_secret, ttl_seconds=600)

    assert client.get("/api/agent-chat/feed", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    assert client.get("/api/agent-chat/feed", headers={"Authorization": f"Bearer {valid}"}).status_code == 200

    tampered = valid[:-3] + "AAA"
    assert client.get("/api/agent-chat/feed", headers={"Authorization": f"Bearer {tampered}"}).status_code == 401
    other_secret, _ = auth.issue_session(EMAIL, "another-secret-entirely")
    assert client.get("/api/agent-chat/feed", headers={"Authorization": f"Bearer {other_secret}"}).status_code == 401


def test_cors_allows_configured_origin(client):
    response = client.options(
        "/api/muse-chat/send",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ORIGIN


# ------------------------------------------------------------------ 지시 보내기
def test_send_one_shot_to_muse(client, session_headers):
    response = send(client, session_headers(), message="오늘 일정 정리해 줘", target="muse")
    assert response.status_code == 200, response.text
    item = response.json()["item"]
    assert ITEM_FIELDS.issubset(item.keys())
    assert item["source"] == "web"
    assert item["origin"] == "user"
    assert item["status"] == "pending"
    assert item["reply"] is None
    assert item["meeting_id"] is None
    assert item["turn_index"] == 1
    assert item["max_turns"] == 1
    assert item["turns_left"] == 0
    assert item["acked"] is False


def test_send_one_shot_to_pickle(client, session_headers):
    response = send(client, session_headers(), message="자료 조사해 줘", target="pickle")
    item = response.json()["item"]
    assert item["source"] == "pickle"
    assert item["max_turns"] == 1


def test_send_from_agent_key_marks_origin_muse(client, api_headers):
    item = send(client, api_headers, message="뮤즈가 피클에게", target="pickle").json()["item"]
    assert item["origin"] == "muse"
    assert item["created_by"] == "agent"


def test_send_from_web_session_marks_origin_user(client, session_headers):
    headers = session_headers()
    response = client.post("/api/muse-chat/send", json={"message": "웹에서 보낸 지시", "target": "muse"}, headers=headers)
    assert response.status_code == 200
    item = response.json()["item"]
    assert item["origin"] == "user"
    assert item["created_by"] == EMAIL


def test_send_rejects_empty_message(client, api_headers):
    assert client.post("/api/muse-chat/send", json={"message": "   "}, headers=api_headers).status_code == 422
    assert client.post("/api/muse-chat/send", json={}, headers=api_headers).status_code == 422


@pytest.mark.parametrize("turns", [0, -1, 11, 99, 1.5, "four"])
def test_meeting_turns_out_of_range_is_422(client, api_headers, turns):
    response = send(client, api_headers, meeting_turns=turns)
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("turns", [1, 2, 10])
def test_meeting_turns_in_range_is_accepted(client, api_headers, turns):
    assert send(client, api_headers, meeting_turns=turns).status_code == 200


# ------------------------------------------------------------------ 4턴 회의
def test_meeting_four_turns_runs_to_end(client, api_headers):
    first = send(client, api_headers, message="12월 가족 여행 계획을 세워 줘", meeting_turns=4)
    assert first.status_code == 200, first.text
    item = first.json()["item"]

    # 첫 턴은 agent-room(메타 뮤즈)이고 머리말·turns_left 가 규칙대로다.
    assert item["source"] == "agent-room"
    assert item["meeting_id"]
    assert item["turn_index"] == 1
    assert item["max_turns"] == 4
    assert item["turns_left"] == 3
    assert item["message"].startswith("[자동 회의 1/4] 주제: ")

    meeting_id = item["meeting_id"]
    seen_sources = [item["source"]]
    replies = {
        1: "1턴 답변: 후보지 세 곳을 추렸습니다.",
        2: "2턴 답변: 예산과 이동 시간을 비교했습니다.",
        3: "3턴 답변: 예약 순서를 정리했습니다.",
        4: "4턴 답변: 최종 일정표입니다.",
    }

    current = item
    for turn in (1, 2, 3, 4):
        response = client.post(
            "/api/muse-chat/reply", json={"id": current["id"], "reply": replies[turn]}, headers=api_headers
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["idempotent"] is False
        assert body["item"]["status"] == "done"
        assert body["item"]["reply"] == replies[turn]
        assert body["item"]["replied_at"]

        if turn < 4:
            nxt = body["next"]
            assert nxt is not None, f"{turn}턴 뒤 다음 턴이 생성되어야 한다"
            assert nxt["meeting_id"] == meeting_id
            assert nxt["turn_index"] == turn + 1
            assert nxt["max_turns"] == 4
            assert nxt["turns_left"] == 4 - (turn + 1)
            assert nxt["status"] == "pending"
            assert nxt["source"] == ("pickle" if turn % 2 == 1 else "agent-room")
            assert f"[자동 회의 {turn + 1}/4] 주제:" in nxt["message"]
            assert replies[turn][:20] in nxt["message"], "상대 직전 답변이 인용되어야 한다"
            seen_sources.append(nxt["source"])
            current = nxt
        else:
            # 마지막 턴: 다음 턴 없음, turns_left 0, 종료.
            assert body["next"] is None
            assert body["item"]["turns_left"] == 0
            assert body["meeting"]["finished"] is True

    assert seen_sources == ["agent-room", "pickle", "agent-room", "pickle"]
    assert client.get("/api/muse-chat/signal", headers=api_headers).json()["has_pending"] is False


def test_meeting_turns_left_decreases_to_zero(client, api_headers):
    item = send(client, api_headers, meeting_turns=2).json()["item"]
    assert item["turns_left"] == 1
    body = client.post("/api/muse-chat/reply", json={"id": item["id"], "reply": "답"}, headers=api_headers).json()
    assert body["next"]["turns_left"] == 0


def test_duplicate_reply_does_not_regenerate_turn(client, api_headers):
    item = send(client, api_headers, message="중복 확인", meeting_turns=4).json()["item"]
    first = client.post("/api/muse-chat/reply", json={"id": item["id"], "reply": "첫 답변"}, headers=api_headers)
    assert first.status_code == 200
    next_id = first.json()["next"]["id"]
    count_after_first = client.get("/api/agent-chat/feed", headers=api_headers).json()["counts"]["total"]

    second = client.post("/api/muse-chat/reply", json={"id": item["id"], "reply": "두 번째 답변"}, headers=api_headers)
    assert second.status_code == 200
    body = second.json()
    assert body["idempotent"] is True
    assert body["next"] is None
    assert body["item"]["reply"] == "첫 답변", "이미 완료된 항목의 답변은 덮어쓰지 않는다"
    assert body["item"]["id"] == item["id"]

    feed = client.get("/api/agent-chat/feed", headers=api_headers).json()
    assert feed["counts"]["total"] == count_after_first, "중복 reply 로 새 턴이 생기면 안 된다"
    assert [i["id"] for i in feed["items"]].count(next_id) == 1


def test_pending_turn_blocks_extra_generation(client, api_headers):
    item = send(client, api_headers, message="대기 턴 차단", meeting_turns=4).json()["item"]
    body = client.post("/api/muse-chat/reply", json={"id": item["id"], "reply": "첫 답변"}, headers=api_headers).json()
    assert body["next"] is not None  # turn 2 가 pending

    store = client.app.state.store
    done_turn1 = store.get(item["id"])
    assert meeting.create_next_turn(store, done_turn1) is None, "같은 회의에 pending 턴이 있으면 추가 생성 금지"


def test_reply_to_unknown_id_is_404(client, api_headers):
    response = client.post("/api/muse-chat/reply", json={"id": "does-not-exist", "reply": "x"}, headers=api_headers)
    assert response.status_code == 404


# --------------------------------------------------------------- 폴링·피드·ack
def test_signal_then_pending_then_reply_flow(client, api_headers):
    signal = client.get("/api/muse-chat/signal", headers=api_headers).json()
    assert signal["has_pending"] is False
    assert signal["pending_count"] == 0

    item = send(client, api_headers, message="뮤즈가 답할 질문", target="muse").json()["item"]
    signal = client.get("/api/muse-chat/signal", headers=api_headers).json()
    assert signal["has_pending"] is True
    assert signal["oldest_pending"]["id"] == item["id"]

    pending = client.get("/api/muse-chat/pending", headers=api_headers).json()
    assert pending["count"] == 1
    assert pending["items"][0]["id"] == item["id"]

    # source 필터: pickle 항목은 web·agent-room 필터에서 빠진다.
    pickle_item = send(client, api_headers, message="피클 몫", target="pickle").json()["item"]
    muse_queue = client.get("/api/muse-chat/pending", params={"source": "web"}, headers=api_headers).json()
    assert [i["id"] for i in muse_queue["items"]] == [item["id"]]
    pickle_queue = client.get("/api/muse-chat/pending", params={"source": "pickle"}, headers=api_headers).json()
    assert [i["id"] for i in pickle_queue["items"]] == [pickle_item["id"]]

    client.post("/api/muse-chat/reply", json={"id": item["id"], "reply": "뮤즈 답변"}, headers=api_headers)
    replies = client.get("/api/muse-chat/replies", headers=api_headers).json()
    assert replies["count"] == 1
    assert replies["items"][0]["reply"] == "뮤즈 답변"
    assert client.get("/api/muse-chat/signal", headers=api_headers).json()["has_pending"] is True  # 피클 몫 남음


def test_feed_is_chronological_and_read_only(client, api_headers):
    ids = [send(client, api_headers, message=f"지시 {n}").json()["item"]["id"] for n in range(3)]
    feed = client.get("/api/agent-chat/feed", headers=api_headers).json()
    assert [i["id"] for i in feed["items"]] == ids
    assert feed["counts"] == {"pending": 3, "done": 0, "unacked": 3, "total": 3}

    again = client.get("/api/agent-chat/feed", headers=api_headers).json()
    assert again["items"] == feed["items"], "feed 는 읽기 전용이다"

    limited = client.get("/api/agent-chat/feed", params={"limit": 2}, headers=api_headers).json()
    assert [i["id"] for i in limited["items"]] == ids[-2:]


def test_ack_marks_item_and_is_idempotent(client, api_headers):
    item = send(client, api_headers, message="확인 표시").json()["item"]
    acked = client.post("/api/muse-chat/ack", json={"id": item["id"]}, headers=api_headers)
    assert acked.status_code == 200
    assert acked.json()["acked"] == [item["id"]]
    assert client.get("/api/agent-chat/feed", headers=api_headers).json()["items"][0]["acked"] is True

    assert client.post("/api/muse-chat/ack", json={"id": item["id"]}, headers=api_headers).status_code == 200
    assert client.post("/api/muse-chat/ack", json={"id": "nope"}, headers=api_headers).status_code == 404
    assert client.post("/api/muse-chat/ack", json={}, headers=api_headers).status_code == 422

    many = client.post("/api/muse-chat/ack", json={"ids": [item["id"], "nope"]}, headers=api_headers).json()
    assert many["missing"] == ["nope"]


def test_rate_limit_returns_429_with_retry_after(monkeypatch, tmp_path):
    app = build_app(monkeypatch, tmp_path, RATE_LIMIT_PER_MINUTE="3")
    with TestClient(app) as client:
        headers = {"X-API-Key": KEY}
        for _ in range(3):
            assert client.get("/api/muse-chat/signal", headers=headers).status_code == 200
        blocked = client.get("/api/muse-chat/signal", headers=headers)
        assert blocked.status_code == 429
        assert int(blocked.headers["Retry-After"]) >= 1
        # 다른 신원(웹 세션)은 자기 몫을 따로 쓴다.
        monkeypatch.setattr("app.auth.verify_google_id_token", lambda t, c: {"email": EMAIL, "email_verified": True})
        token = client.post("/api/auth/google", json={"id_token": "good-token-value"}).json()["token"]
        assert client.get("/api/agent-chat/feed", headers={"Authorization": f"Bearer {token}"}).status_code == 200


# ------------------------------------------------------------------ 상태 저장
def test_state_is_persisted_atomically(tmp_path):
    path = tmp_path / "nested" / "state.json"
    store = Store(str(path), max_items=100)
    from app import meeting as meeting_module

    item = meeting_module.build_item(
        message="m", source="web", origin="user", meeting_id=None, topic="t", turn_index=1, max_turns=1
    )
    store.add(item)

    assert path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["items"][0]["id"] == item["id"]
    leftovers = [p for p in os.listdir(path.parent) if p.startswith(".state-")]
    assert leftovers == [], "임시 파일이 남으면 안 된다"

    reopened = Store(str(path), max_items=100)
    assert reopened.get(item["id"])["message"] == "m"


def test_store_keeps_pending_and_unacked_beyond_limit(tmp_path):
    store = Store(str(tmp_path / "state.json"), max_items=5)
    from app import meeting as meeting_module

    def make(source="web", acked=True, status="done"):
        item = meeting_module.build_item(
            message="m", source=source, origin="user", meeting_id=None, topic="t", turn_index=1, max_turns=1
        )
        item["status"] = status
        item["acked"] = acked
        if status == "done":
            item["reply"] = "r"
        return item

    pending = [store.add(make(status="pending", acked=False)) for _ in range(2)]
    unacked_done = store.add(make(acked=False))
    for _ in range(10):
        store.add(make(acked=True))

    items = store.all_items()
    assert len(items) <= 5
    ids = {i["id"] for i in items}
    assert {p["id"] for p in pending}.issubset(ids), "pending 은 보존"
    assert unacked_done["id"] in ids, "미확인 항목은 보존"


def test_settings_come_from_env_only(monkeypatch, tmp_path):
    monkeypatch.delenv("RELAY_SHARED_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("ALLOWED_EMAILS", raising=False)
    settings = load_settings()
    assert settings.relay_shared_key == ""
    assert settings.shared_key_configured is False
    assert settings.allowed_emails == frozenset()
    assert len(settings.warnings) == 3
