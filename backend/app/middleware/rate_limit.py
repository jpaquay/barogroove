"""Lightweight, thread-safe per-IP/user token-bucket rate limiter (pure ASGI).

Protects expensive / abuse-prone endpoints:
- ``/api/forge*``
- ``/api/surfaces/action``
- ``/api/sky/vector``

Implemented as pure ASGI middleware so SSE streams are never buffered.
In ``local`` / ``test`` environments, enforcement is bypassed by default
unless ``enforce_in_local=True`` (or ``BG_RATE_LIMIT_ENFORCE_IN_LOCAL=1``),
keeping offline test harnesses deterministic while still allowing explicit
429 regression tests.
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

_PROTECTED_EXACT: frozenset[str] = frozenset(
    {"/api/surfaces/action", "/api/sky/vector", "/api/audio/preview"}
)
_PROTECTED_PREFIXES: tuple[str, ...] = (
    "/api/forge",
    "/api/advisor",
    "/api/discover",
    "/api/dataviz",
    "/api/almanac",
)
_AI_HEAVY_PREFIXES: frozenset[str] = frozenset({"/api/advisor", "/api/discover", "/api/dataviz"})


def _route_group(path: str) -> str | None:
    if path in _PROTECTED_EXACT:
        return path
    for prefix in _PROTECTED_PREFIXES:
        if path == prefix or path.startswith(f"{prefix}/"):
            return prefix
    return None


@dataclass
class _Bucket:
    tokens: float
    last_refill: float


class TokenBucketLimiter:
    """Thread-safe, bounded-memory per-key token bucket."""

    def __init__(
        self,
        *,
        requests_per_minute: int = 60,
        burst: int = 20,
        max_keys: int = 4096,
    ) -> None:
        self._rpm = max(1, int(requests_per_minute))
        self._capacity = float(max(1, int(burst)))
        self._refill_per_sec = self._rpm / 60.0
        self._max_keys = max(16, int(max_keys))
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def capacity(self) -> int:
        return int(self._capacity)

    def allow(self, key: str, *, now: float | None = None) -> tuple[bool, int, int]:
        """Consume 1 token for ``key``.

        Returns ``(allowed, remaining_tokens, retry_after_seconds)``.
        """
        ts = time.monotonic() if now is None else now
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                while len(self._buckets) >= self._max_keys:
                    self._buckets.popitem(last=False)
                bucket = _Bucket(tokens=self._capacity, last_refill=ts)
                self._buckets[key] = bucket
            else:
                self._buckets.move_to_end(key)
                elapsed = max(0.0, ts - bucket.last_refill)
                if elapsed > 0.0:
                    bucket.tokens = min(self._capacity, bucket.tokens + elapsed * self._refill_per_sec)
                    bucket.last_refill = ts

            if bucket.tokens >= 1.0:
                bucket.tokens -= 1.0
                return True, max(0, int(bucket.tokens)), 0

            deficit = 1.0 - bucket.tokens
            retry_after = max(1, int(math.ceil(deficit / self._refill_per_sec)))
            return False, 0, retry_after

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


def _client_key(scope: Scope, headers: Headers) -> str:
    """Derive a per-user or per-IP rate-limit key from verified identity or rightmost hop.

    Never trusts raw unverified ``Authorization`` headers (which would let any
    caller rotate dummy bearer tokens to bypass throttling) or the leftmost
    client-controlled entry of ``X-Forwarded-For``.
    """
    state = scope.get("state")
    if state is not None:
        user = state.get("user") if isinstance(state, Mapping) else getattr(state, "user", None)
        uid = getattr(user, "uid", None)
        if isinstance(uid, str) and uid.strip():
            return f"uid:{uid.strip()}"

    xff = (headers.get("x-forwarded-for") or "").strip()
    if xff:
        parts = [part.strip() for part in xff.split(",") if part.strip()]
        if parts:
            return f"ip:{parts[-1]}"

    client = scope.get("client")
    if client and isinstance(client, (tuple, list)) and client[0]:
        return f"ip:{client[0]}"
    return "ip:unknown"


class RateLimitMiddleware:
    """Pure-ASGI token-bucket rate limiter for protected BAROGROOVE routes."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        enabled: bool = True,
        requests_per_minute: int = 60,
        burst: int = 20,
        is_local: bool = False,
        enforce_in_local: bool = False,
        limiter: TokenBucketLimiter | None = None,
    ) -> None:
        self.app = app
        self._active = bool(enabled) and (not is_local or bool(enforce_in_local))
        self._limiter = limiter or TokenBucketLimiter(
            requests_per_minute=requests_per_minute,
            burst=burst,
        )
        self._ai_limiter = (
            limiter
            if limiter is not None
            else TokenBucketLimiter(
                requests_per_minute=min(int(requests_per_minute), 30),
                burst=min(int(burst), 15),
            )
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self._active or scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        group = _route_group(path)
        if group is None:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        key = f"{group}|{_client_key(scope, headers)}"
        active_limiter = self._ai_limiter if group in _AI_HEAVY_PREFIXES else self._limiter
        allowed, remaining, retry_after = active_limiter.allow(key)
        if allowed:
            await self.app(scope, receive, send)
            return

        body = json.dumps(
            {
                "error": "rate_limit_exceeded",
                "detail": "Too many requests. Please retry shortly.",
                "retry_after": retry_after,
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"retry-after", str(retry_after).encode("ascii")),
                    (b"x-ratelimit-limit", str(active_limiter.capacity).encode("ascii")),
                    (b"x-ratelimit-remaining", str(remaining).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})
