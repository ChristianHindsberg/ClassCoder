"""In-memory rate limits and live-job counters (one API process; they reset on restart).

Good enough for one server. With several API processes each would count on its own, so the real
limits would be that many times higher.
"""

import threading
import time
from collections import deque
from contextlib import contextmanager

from fastapi import HTTPException

MAX_LIVE_JOBS_PER_USER = 2
# Every this many calls, a window drops every key whose hits have all expired.
SWEEP_EVERY = 1000


def _clock() -> float:
    return time.monotonic()


class SlidingWindow:
    """Counts amounts per key over the last `seconds`.

    Memory stays bounded by the keys used within the window: a key is deleted as soon as it is
    found empty, and a sweep every SWEEP_EVERY calls removes keys nobody asks about any more.
    """

    def __init__(self, seconds: float):
        self.seconds = seconds
        self._lock = threading.Lock()
        self._hits: dict[str, deque] = {}
        self._calls = 0

    def _expire(self, key: str, now: float) -> int:
        """Drops the key's expired hits and returns what is left (the key is deleted if nothing is)."""
        hits = self._hits.get(key)
        if hits is None:
            return 0
        while hits and hits[0][0] <= now - self.seconds:
            hits.popleft()
        if not hits:
            del self._hits[key]
            return 0
        return sum(amount for _, amount in hits)

    def _tick(self, now: float) -> None:
        self._calls += 1
        if self._calls % SWEEP_EVERY == 0:
            for key in list(self._hits):
                self._expire(key, now)

    def allow(self, key: str, *, limit: int, amount: int = 1) -> bool:
        """Records the amount and returns True if it fits under the limit; otherwise records nothing."""
        with self._lock:
            now = _clock()
            self._tick(now)
            if self._expire(key, now) + amount > limit:
                return False
            self._hits.setdefault(key, deque()).append((now, amount))
            return True

    def would_allow(self, key: str, *, limit: int, amount: int = 1) -> bool:
        with self._lock:
            now = _clock()
            self._tick(now)
            return self._expire(key, now) + amount <= limit

    def record(self, key: str, amount: int = 1) -> None:
        with self._lock:
            now = _clock()
            self._tick(now)
            self._hits.setdefault(key, deque()).append((now, amount))

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._hits)

    def __len__(self) -> int:
        with self._lock:
            return len(self._hits)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
            self._calls = 0


class LiveJobs:
    """How many runs, test runs and submits each user has going right now."""

    def __init__(self):
        self._lock = threading.Lock()
        self._counts: dict[int, int] = {}

    def acquire(self, user_id: int) -> bool:
        with self._lock:
            if self._counts.get(user_id, 0) >= MAX_LIVE_JOBS_PER_USER:
                return False
            self._counts[user_id] = self._counts.get(user_id, 0) + 1
            return True

    def release(self, user_id: int) -> None:
        with self._lock:
            left = self._counts.get(user_id, 0) - 1
            if left > 0:
                self._counts[user_id] = left
            else:
                self._counts.pop(user_id, None)

    def count(self, user_id: int) -> int:
        with self._lock:
            return self._counts.get(user_id, 0)

    def reset(self) -> None:
        with self._lock:
            self._counts.clear()


TOO_MANY_JOBS = "You already have two programs or tests running. Wait for one to finish."

live_jobs = LiveJobs()
# Failed logins, three ways (app/routes/auth.py). Separate windows, one length each.
login_pair_failures = SlidingWindow(15 * 60)  # one address trying one email
login_email_failures = SlidingWindow(60 * 60)  # one email, from anywhere
login_address_failures = SlidingWindow(15 * 60)  # one address, any email
reset_link_failures = SlidingWindow(15 * 60)  # wrong or used password reset links, per address
demo_logins = SlidingWindow(60)  # one-click demo logins per address (demo mode only)
event_batches = SlidingWindow(60)
event_bytes = SlidingWindow(60)
tutor_questions_minute = SlidingWindow(60)
tutor_questions_day = SlidingWindow(24 * 60 * 60)
WINDOWS = (
    login_pair_failures,
    login_email_failures,
    login_address_failures,
    reset_link_failures,
    demo_logins,
    event_batches,
    event_bytes,
    tutor_questions_minute,
    tutor_questions_day,
)


@contextmanager
def live_job(user_id: int):
    """For routes: 429 if the user already has the maximum number of live jobs."""
    if not live_jobs.acquire(user_id):
        raise HTTPException(429, TOO_MANY_JOBS)
    try:
        yield
    finally:
        live_jobs.release(user_id)


def reset_all() -> None:
    live_jobs.reset()
    for window in WINDOWS:
        window.reset()
