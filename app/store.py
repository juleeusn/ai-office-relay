"""/tmp JSON 상태 저장소. 원자적 쓰기, 최대 100건 유지(pending·미확인은 보존)."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from threading import RLock

STATUS_PENDING = "pending"
STATUS_DONE = "done"
SOURCE_WEB = "web"
SOURCE_AGENT_ROOM = "agent-room"
SOURCE_PICKLE = "pickle"
MUSE_SOURCES = (SOURCE_WEB, SOURCE_AGENT_ROOM)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def new_id() -> str:
    return uuid.uuid4().hex[:16]


class Store:
    def __init__(self, path: str, max_items: int = 100):
        self.path = path
        self.max_items = max_items
        self._lock = RLock()
        self._items: dict[str, dict] = {}
        self._load()

    # ------------------------------------------------------------------ 파일
    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return
        except (json.JSONDecodeError, OSError):
            # 깨진 파일은 버리지 않고 옆에 남겨 둔 뒤 빈 상태로 시작한다.
            try:
                os.replace(self.path, f"{self.path}.corrupt")
            except OSError:
                pass
            return
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and item.get("id"):
                    self._items[str(item["id"])] = item

    def _persist(self) -> None:
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)
        payload = {"version": 1, "saved_at": now_iso(), "items": self._ordered()}
        fd, tmp_path = tempfile.mkstemp(prefix=".state-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)  # 원자적 교체
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _ordered(self) -> list[dict]:
        return sorted(self._items.values(), key=lambda i: (i.get("created_at", ""), i.get("id", "")))

    # ------------------------------------------------------------------ 정리
    def _trim(self) -> None:
        if len(self._items) <= self.max_items:
            return
        ordered = self._ordered()
        keep: list[dict] = []
        droppable: list[dict] = []
        for item in ordered:
            protected = item.get("status") == STATUS_PENDING or not item.get("acked", False)
            (keep if protected else droppable).append(item)
        budget = max(0, self.max_items - len(keep))
        kept_ids = {i["id"] for i in keep}
        # 오래된 완료·확인 항목부터 버리고, 남는 몫은 최신 것부터 채운다.
        for item in sorted(droppable, key=lambda i: i.get("created_at", ""), reverse=True)[:budget]:
            kept_ids.add(item["id"])
        self._items = {i["id"]: i for i in self._items.values() if i["id"] in kept_ids}

    # ------------------------------------------------------------------ 읽기
    def all_items(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._ordered())

    def get(self, item_id: str) -> dict | None:
        with self._lock:
            item = self._items.get(str(item_id))
            return copy.deepcopy(item) if item else None

    def feed(self, limit: int = 200) -> list[dict]:
        items = self.all_items()
        if limit > 0:
            items = items[-limit:]
        return items

    def pending(self, sources: tuple[str, ...] | None = None) -> list[dict]:
        with self._lock:
            return copy.deepcopy(
                [
                    i
                    for i in self._ordered()
                    if i.get("status") == STATUS_PENDING and (sources is None or i.get("source") in sources)
                ]
            )

    def done_replies(self, since: str | None = None, limit: int = 100) -> list[dict]:
        with self._lock:
            items = [
                i
                for i in self._ordered()
                if i.get("status") == STATUS_DONE and i.get("reply") and (not since or i.get("replied_at", "") >= since)
            ]
        return items[-limit:] if limit > 0 else items

    def counts(self) -> dict:
        with self._lock:
            items = list(self._items.values())
        return {
            "pending": sum(1 for i in items if i.get("status") == STATUS_PENDING),
            "done": sum(1 for i in items if i.get("status") == STATUS_DONE),
            "unacked": sum(1 for i in items if not i.get("acked", False)),
            "total": len(items),
        }

    def has_pending_turn(self, meeting_id: str | None) -> bool:
        if not meeting_id:
            return False
        with self._lock:
            return any(
                i.get("meeting_id") == meeting_id and i.get("status") == STATUS_PENDING for i in self._items.values()
            )

    def has_turn(self, meeting_id: str | None, turn_index: int) -> bool:
        if not meeting_id:
            return False
        with self._lock:
            return any(
                i.get("meeting_id") == meeting_id and int(i.get("turn_index", 1)) == int(turn_index)
                for i in self._items.values()
            )

    # ------------------------------------------------------------------ 쓰기
    def add(self, item: dict) -> dict:
        with self._lock:
            self._items[str(item["id"])] = copy.deepcopy(item)
            self._trim()
            self._persist()
            return copy.deepcopy(item)

    def update(self, item_id: str, **fields) -> dict | None:
        with self._lock:
            item = self._items.get(str(item_id))
            if item is None:
                return None
            item.update(fields)
            self._persist()
            return copy.deepcopy(item)

    def complete(self, item_id: str, reply: str) -> tuple[dict | None, bool]:
        """pending을 done으로 바꾼다. 이미 done이면 (항목, False)를 돌려준다."""
        with self._lock:
            item = self._items.get(str(item_id))
            if item is None:
                return None, False
            if item.get("status") == STATUS_DONE:
                return copy.deepcopy(item), False
            item["reply"] = reply
            item["status"] = STATUS_DONE
            item["replied_at"] = now_iso()
            self._persist()
            return copy.deepcopy(item), True

    def ack(self, item_id: str) -> dict | None:
        return self.update(item_id, acked=True, acked_at=now_iso())

    def reset(self) -> None:
        """테스트용."""
        with self._lock:
            self._items.clear()
            self._persist()
