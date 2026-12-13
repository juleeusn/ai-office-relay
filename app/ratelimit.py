"""분당 요청 제한(슬라이딩 윈도, 프로세스 메모리)."""

from __future__ import annotations

import time
from collections import deque
from threading import Lock


class RateLimiter:
    def __init__(self, limit_per_minute: int, window_seconds: int = 60):
        self.limit = max(1, int(limit_per_minute))
        self.window = float(window_seconds)
        self._hits: dict[str, deque[float]] = {}
        self._lock = Lock()

    def check(self, identity: str, now: float | None = None) -> tuple[bool, int]:
        """(허용 여부, 초과 시 기다릴 초)를 돌려준다."""
        current = time.monotonic() if now is None else float(now)
        cutoff = current - self.window
        with self._lock:
            bucket = self._hits.setdefault(identity, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry_after = max(1, int(round(bucket[0] + self.window - current)) + 0)
                return False, retry_after or 1
            bucket.append(current)
            return True, 0
