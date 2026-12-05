"""Bounded in-process request rate limiting.

This limiter is intentionally process-local.  It is useful for a single
development worker and tests, but is not a distributed abuse-control system.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from ipaddress import ip_address


class RateLimitError(ValueError):
    """Raised for invalid limiter configuration or keys."""


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int
    reset_at: float


class InMemoryRateLimiter:
    """A bounded sliding-window limiter with injectable monotonic time."""

    def __init__(
        self,
        *,
        limit: int = 60,
        window_seconds: float = 60,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if limit <= 0 or window_seconds <= 0 or max_keys <= 0:
            raise RateLimitError("limit, window, and max_keys must be positive")
        self.limit = limit
        self.window_seconds = float(window_seconds)
        self.max_keys = max_keys
        self._clock = clock
        self._events: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, key: str, *, cost: int = 1) -> RateLimitDecision:
        if not isinstance(key, str) or not key:
            raise RateLimitError("rate-limit key must be non-empty text")
        if cost <= 0 or cost > self.limit:
            raise RateLimitError("cost must be between 1 and the configured limit")
        now = self._clock()
        with self._lock:
            events = self._events.get(key)
            if events is None:
                events = deque()
                self._events[key] = events
            else:
                self._events.move_to_end(key)
            cutoff = now - self.window_seconds
            while events and events[0] <= cutoff:
                events.popleft()
            allowed = len(events) + cost <= self.limit
            if allowed:
                events.extend([now] * cost)
            if not events:
                self._events.pop(key, None)
            self._evict_if_needed()
            remaining = max(0, self.limit - len(events))
            oldest = events[0] if events else now
            reset_at = oldest + self.window_seconds
            retry_after = max(0, int(reset_at - now + 0.999))
            return RateLimitDecision(
                allowed=allowed,
                limit=self.limit,
                remaining=remaining,
                retry_after_seconds=retry_after if not allowed else 0,
                reset_at=reset_at,
            )

    def clear(self) -> None:
        with self._lock:
            self._events.clear()

    def _evict_if_needed(self) -> None:
        while len(self._events) > self.max_keys:
            self._events.popitem(last=False)


def client_identifier(
    request: object,
    *,
    trusted_proxy_ips: Iterable[str] = (),
) -> str:
    """Return a client key without trusting spoofable forwarding headers.

    ``X-Forwarded-For`` is considered only when the direct peer address is in
    the explicit trusted-proxy set.  The first valid address in the header is
    then used; malformed values fall back to the direct peer.
    """

    client = getattr(request, "client", None)
    direct_host = getattr(client, "host", None) or "unknown"
    trusted = {_normalise_ip(value) for value in trusted_proxy_ips}
    if _normalise_ip(direct_host) in trusted:
        headers = getattr(request, "headers", {})
        forwarded = headers.get("x-forwarded-for", "")
        for candidate in (item.strip() for item in forwarded.split(",")):
            if _is_ip(candidate):
                return candidate
    return str(direct_host)


def _normalise_ip(value: str) -> str:
    try:
        return str(ip_address(value))
    except ValueError:
        return value.strip().lower()


def _is_ip(value: str) -> bool:
    try:
        ip_address(value)
    except ValueError:
        return False
    return True
