"""자동 회의 턴 생성 규칙.

- meeting_turns 1~10, 1이면 1회 질문, 2 이상이면 회의.
- 회의 첫 턴은 source="agent-room".
- 뮤즈(web·agent-room) 다음은 pickle, pickle 다음은 agent-room으로 번갈아 생성.
- 본문에 `[자동 회의 n/max] 주제:` 머리말과 상대 직전 답변 인용을 넣어 맥락을 넘긴다.
- turns_left = max_turns - turn_index, 0이면 종료.
"""

from __future__ import annotations

from .store import SOURCE_AGENT_ROOM, SOURCE_PICKLE, SOURCE_WEB, STATUS_PENDING, new_id, now_iso

MIN_TURNS = 1
MAX_TURNS = 10
DEFAULT_TURNS = 1
QUOTE_LIMIT = 600

SPEAKER_LABEL = {
    SOURCE_WEB: "메타 뮤즈",
    SOURCE_AGENT_ROOM: "메타 뮤즈",
    SOURCE_PICKLE: "피클 AI",
}

RELAY_INSTRUCTION = {
    SOURCE_PICKLE: "위 주제와 직전 답변을 이어받아 실행 관점에서 답해 주세요.",
    SOURCE_AGENT_ROOM: "위 답변을 이어받아 보완하고 정리해 주세요.",
}


def header(turn_index: int, max_turns: int, topic: str) -> str:
    return f"[자동 회의 {turn_index}/{max_turns}] 주제: {topic}"


def first_message(topic: str, message: str, max_turns: int) -> str:
    if max_turns <= 1:
        return message
    return f"{header(1, max_turns, topic)}\n\n{message}"


def next_source(source: str) -> str:
    return SOURCE_PICKLE if source in (SOURCE_WEB, SOURCE_AGENT_ROOM) else SOURCE_AGENT_ROOM


def quote_reply(reply: str, limit: int = QUOTE_LIMIT) -> str:
    text = " ".join((reply or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def relay_message(topic: str, turn_index: int, max_turns: int, prev_source: str, prev_reply: str, target: str) -> str:
    quoted = quote_reply(prev_reply)
    speaker = SPEAKER_LABEL.get(prev_source, "상대")
    lines = [header(turn_index, max_turns, topic), ""]
    if quoted:
        lines.append(f"> {speaker}의 직전 답변: {quoted}")
        lines.append("")
    lines.append(RELAY_INSTRUCTION.get(target, "이어서 답해 주세요."))
    return "\n".join(lines)


def build_item(
    *,
    message: str,
    source: str,
    origin: str,
    meeting_id: str | None,
    topic: str,
    turn_index: int,
    max_turns: int,
) -> dict:
    return {
        "id": new_id(),
        "message": message,
        "source": source,
        "origin": origin,
        "status": STATUS_PENDING,
        "reply": None,
        "created_at": now_iso(),
        "replied_at": None,
        "acked": False,
        "meeting_id": meeting_id,
        "topic": topic,
        "turn_index": turn_index,
        "max_turns": max_turns,
        "turns_left": max_turns - turn_index,
    }


def create_next_turn(store, item: dict) -> dict | None:
    """완료된 회의 항목 뒤에 다음 턴을 큐에 넣는다. 규칙에 걸리면 None."""
    max_turns = int(item.get("max_turns") or 1)
    if max_turns <= 1:
        return None
    meeting_id = item.get("meeting_id")
    if not meeting_id:
        return None
    turn_index = int(item.get("turn_index") or 1)
    if turn_index >= max_turns:
        return None
    if store.has_pending_turn(meeting_id):  # 무한루프 방지 3: 대기 턴이 있으면 추가 생성 금지
        return None
    next_index = turn_index + 1
    if store.has_turn(meeting_id, next_index):  # 같은 턴 중복 생성 금지
        return None

    target = next_source(item.get("source", ""))
    topic = item.get("topic") or ""
    message = relay_message(topic, next_index, max_turns, item.get("source", ""), item.get("reply") or "", target)
    next_item = build_item(
        message=message,
        source=target,
        origin="muse",
        meeting_id=meeting_id,
        topic=topic,
        turn_index=next_index,
        max_turns=max_turns,
    )
    return store.add(next_item)
