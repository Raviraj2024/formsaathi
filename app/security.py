from __future__ import annotations

import hmac
import secrets
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

from .crypto import hash_password, verify_password


def new_csrf() -> str:
    return secrets.token_urlsafe(24)


def require_csrf(request: Request) -> None:
    expected = request.session.get("csrf")
    supplied = request.headers.get("x-csrf-token")
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        raise HTTPException(403, "Invalid CSRF token")


class RateLimiter:
    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window: int) -> None:
        now = time.monotonic()
        events = self._events[key]
        while events and events[0] < now - window:
            events.popleft()
        if len(events) >= limit:
            raise HTTPException(429, "Please wait before trying again")
        events.append(now)


limiter = RateLimiter()
