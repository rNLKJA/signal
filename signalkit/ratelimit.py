"""
signalkit/ratelimit.py
======================
Sliding-window rate limiter for the public answer routes.

An answer is expensive: it can trigger LLM spend, and every one writes an audit
entry to the decision Volume. So several limits use this class: each visitor's own
and one for all visitors together (signalkit/api.py), and one on paid model calls
(signalkit/analyst/core.py). Only the last one holds even if a visitor finds a way
to look like many visitors.

In-process state is intentional: the demo runs as a single container. If
the app ever scales out, each container enforces its own window, so the
effective global limit is (limit x containers) — acceptable for a demo,
documented here so nobody mistakes it for a distributed limiter.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from collections.abc import Callable

DEFAULT_LIMIT = 20
DEFAULT_WINDOW_SECONDS = 60.0


class RateLimiter:
    """Sliding-window counter per client key (typically an IP address)."""

    def __init__(
        self,
        limit: int | None = None,
        window_seconds: float | None = None,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit if limit is not None else int(
            os.environ.get("SIGNAL_RATE_LIMIT", DEFAULT_LIMIT)
        )
        self.window = window_seconds if window_seconds is not None else float(
            os.environ.get("SIGNAL_RATE_WINDOW", DEFAULT_WINDOW_SECONDS)
        )
        self._now = now
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, cost: int = 1) -> float | None:
        """Record ``cost`` hits for ``key``. Returns None if allowed, or the number
        of seconds until enough slots free up if the limit is exceeded.

        A limit of 0 or below disables limiting entirely.
        """
        if self.limit <= 0:
            return None
        now = self._now()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            over = len(hits) + cost - self.limit
            if over > 0:
                last_to_go = hits[min(over, len(hits)) - 1] if hits else now
                return round(self.window - (now - last_to_go), 1)
            hits.extend([now] * cost)
            # Opportunistic cleanup so idle clients don't accumulate forever.
            if len(self._hits) > 10_000:
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] >= self.window]:
                    del self._hits[k]
            return None

    def remaining(self, key: str) -> int:
        """Requests left in the current window for ``key`` (for X-RateLimit-*)."""
        if self.limit <= 0:
            return self.limit
        now = self._now()
        with self._lock:
            hits = self._hits.get(key)
            if not hits:
                return self.limit
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            return max(0, self.limit - len(hits))
