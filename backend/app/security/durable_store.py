"""Durable multi-instance TTL state store with bounded LRU memory fallback.

Provides a clean ``DurableTTLStore`` protocol and two implementations:

* :class:`MemoryTTLStore` — thread-safe, bounded-LRU in-process store with
  monotonic TTL expiry. Used in ``BG_ENVIRONMENT=local`` / tests and as the
  graceful fallback when Firestore is unavailable.
* :class:`FirestoreTTLStore` — persists entries to a Firestore collection with
  a native UTC ``expire_at`` TTL timestamp field so Cloud Run deployments with
  ``maxScale > 1`` share ephemeral state across replicas and rolling restarts.
  Lazily imports ``google.cloud.firestore`` and falls back cleanly to
  :class:`MemoryTTLStore` if Firestore is unconfigured, unavailable, or
  ``BG_ENVIRONMENT=local``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from ..config import get_settings

log = logging.getLogger("barogroove.security.durable_store")

__all__ = [
    "DurableTTLStore",
    "MemoryTTLStore",
    "FirestoreTTLStore",
    "build_ttl_store",
]


@runtime_checkable
class DurableTTLStore(Protocol):
    """Protocol for bounded, TTL-expiring key-value stores."""

    def get(self, key: str) -> dict[str, Any] | None:
        """Return the stored payload for ``key``, or ``None`` if missing/expired."""
        ...

    def set(self, key: str, value: Mapping[str, Any], *, ttl_s: float | None = None) -> None:
        """Store ``value`` under ``key`` with a TTL in seconds."""
        ...

    def pop(self, key: str) -> dict[str, Any] | None:
        """Atomically retrieve and remove ``key``, returning ``None`` if missing/expired."""
        ...

    def delete(self, key: str) -> bool:
        """Remove ``key`` if present; return ``True`` if an entry was removed."""
        ...

    def list_values(self, *, limit: int = 100) -> list[tuple[str, dict[str, Any]]]:
        """Return up to ``limit`` non-expired ``(key, payload)`` pairs, newest first."""
        ...

    def clear(self) -> None:
        """Clear local state."""
        ...

    def __len__(self) -> int:
        """Number of live entries currently held locally."""
        ...


@dataclass(slots=True)
class _MemoryEntry:
    value: dict[str, Any]
    expires_at: float
    created_at: float


class MemoryTTLStore:
    """Thread-safe, bounded-LRU in-memory store with monotonic TTL expiry."""

    def __init__(
        self,
        *,
        max_items: int = 512,
        default_ttl_s: float = 600.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._max_items = max(1, int(max_items))
        self._default_ttl_s = float(default_ttl_s)
        self._clock = clock
        self._entries: OrderedDict[str, _MemoryEntry] = OrderedDict()
        self._lock = threading.RLock()

    def _now(self) -> float:
        return self._clock() if self._clock is not None else time.monotonic()

    def _prune_locked(self, now: float) -> None:
        expired_keys = [k for k, entry in self._entries.items() if entry.expires_at <= now]
        for k in expired_keys:
            self._entries.pop(k, None)

    def get(self, key: str) -> dict[str, Any] | None:
        now = self._now()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return dict(entry.value)

    def set(self, key: str, value: Mapping[str, Any], *, ttl_s: float | None = None) -> None:
        ttl = self._default_ttl_s if ttl_s is None else float(ttl_s)
        now = self._now()
        with self._lock:
            if ttl <= 0.0:
                self._entries.pop(key, None)
                return
            if key in self._entries:
                self._entries[key] = _MemoryEntry(
                    value=dict(value),
                    expires_at=now + ttl,
                    created_at=now,
                )
                self._entries.move_to_end(key)
                return
            if len(self._entries) >= self._max_items:
                self._prune_locked(now)
            while len(self._entries) >= self._max_items:
                self._entries.popitem(last=False)
            self._entries[key] = _MemoryEntry(
                value=dict(value),
                expires_at=now + ttl,
                created_at=now,
            )

    def pop(self, key: str) -> dict[str, Any] | None:
        now = self._now()
        with self._lock:
            entry = self._entries.pop(key, None)
            if entry is None or entry.expires_at <= now:
                return None
            return dict(entry.value)

    def delete(self, key: str) -> bool:
        with self._lock:
            return self._entries.pop(key, None) is not None

    def list_values(self, *, limit: int = 100) -> list[tuple[str, dict[str, Any]]]:
        now = self._now()
        cap = max(1, int(limit))
        with self._lock:
            self._prune_locked(now)
            out: list[tuple[str, dict[str, Any]]] = []
            for k, entry in reversed(self._entries.items()):
                out.append((k, dict(entry.value)))
                if len(out) >= cap:
                    break
            return out

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        now = self._now()
        with self._lock:
            self._prune_locked(now)
            return len(self._entries)


class FirestoreTTLStore:
    """Multi-instance TTL store backed by Firestore with local LRU fallback.

    Writes each document with a UTC ``expire_at`` field compatible with
    Firestore native TTL policies. When running locally (``BG_ENVIRONMENT=local``)
    or when Firestore is unconfigured/unreachable, degrades cleanly to its
    internal :class:`MemoryTTLStore`.
    """

    def __init__(
        self,
        collection_name: str,
        *,
        max_items: int = 512,
        default_ttl_s: float = 600.0,
        client: Any = None,
        wall_clock: Callable[[], float] | None = None,
        mono_clock: Callable[[], float] | None = None,
    ) -> None:
        self._collection_name = collection_name
        self._default_ttl_s = float(default_ttl_s)
        self._explicit_client = client
        self._lazy_client: Any = None
        self._client_failed = False
        self._wall_clock = wall_clock
        self._fallback = MemoryTTLStore(
            max_items=max_items,
            default_ttl_s=default_ttl_s,
            clock=mono_clock,
        )
        self._lock = threading.RLock()

    @staticmethod
    def _doc_id(key: str) -> str:
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    def _now_wall(self) -> float:
        return self._wall_clock() if self._wall_clock is not None else time.time()

    def _collection(self) -> Any | None:
        if self._explicit_client is not None:
            try:
                return self._explicit_client.collection(self._collection_name)
            except Exception as exc:  # noqa: BLE001
                log.debug("durable_store explicit client error (%s): %s", self._collection_name, exc)
                return None

        try:
            settings = get_settings()
            if getattr(settings, "is_local", True) or not getattr(settings, "has_firestore", False):
                return None
        except Exception:  # noqa: BLE001
            return None

        if self._client_failed:
            return None

        with self._lock:
            if self._lazy_client is None:
                try:
                    from google.cloud import firestore  # noqa: PLC0415

                    project = (
                        getattr(settings, "firebase_project_id", "")
                        or getattr(settings, "gcp_project", "")
                        or None
                    )
                    database = getattr(settings, "firestore_database", "(default)")
                    if database and database != "(default)":
                        self._lazy_client = firestore.Client(project=project, database=database)
                    else:
                        self._lazy_client = firestore.Client(project=project)
                except Exception as exc:  # noqa: BLE001
                    self._client_failed = True
                    log.debug(
                        "durable_store firestore unavailable for %s, falling back to memory: %s",
                        self._collection_name,
                        type(exc).__name__,
                    )
                    return None
            return self._lazy_client.collection(self._collection_name)

    @staticmethod
    def _extract_expire_epoch(data: Mapping[str, Any]) -> float | None:
        expire_at = data.get("expire_at")
        if isinstance(expire_at, datetime):
            if expire_at.tzinfo is None:
                return expire_at.replace(tzinfo=UTC).timestamp()
            return expire_at.timestamp()
        epoch = data.get("expires_at_epoch")
        if isinstance(epoch, (int, float)):
            return float(epoch)
        return None

    @classmethod
    def _is_expired(cls, data: Mapping[str, Any], now_wall: float) -> bool:
        expire_epoch = cls._extract_expire_epoch(data)
        return expire_epoch is not None and expire_epoch <= now_wall

    @classmethod
    def _remaining_ttl(cls, data: Mapping[str, Any], now_wall: float, default_ttl_s: float) -> float:
        expire_epoch = cls._extract_expire_epoch(data)
        if expire_epoch is None:
            return default_ttl_s
        return max(0.0, expire_epoch - now_wall)

    def get(self, key: str) -> dict[str, Any] | None:
        col = self._collection()
        if col is not None:
            try:
                doc_ref = col.document(self._doc_id(key))
                snap = doc_ref.get()
                if not getattr(snap, "exists", False):
                    self._fallback.delete(key)
                    return None
                data = snap.to_dict() or {}
                now_wall = self._now_wall()
                if self._is_expired(data, now_wall):
                    with contextlib.suppress(Exception):
                        doc_ref.delete()
                    self._fallback.delete(key)
                    return None
                payload = data.get("payload")
                if not isinstance(payload, Mapping):
                    return None
                out = dict(payload)
                rem = self._remaining_ttl(data, now_wall, self._default_ttl_s)
                if rem > 0.0:
                    self._fallback.set(key, out, ttl_s=rem)
                return out
            except Exception as exc:  # noqa: BLE001
                log.debug(
                    "durable_store firestore get degraded (%s): %s",
                    self._collection_name,
                    type(exc).__name__,
                )
        return self._fallback.get(key)

    def set(self, key: str, value: Mapping[str, Any], *, ttl_s: float | None = None) -> None:
        ttl = self._default_ttl_s if ttl_s is None else float(ttl_s)
        if ttl <= 0.0:
            self.delete(key)
            return
        self._fallback.set(key, value, ttl_s=ttl)
        col = self._collection()
        if col is not None:
            try:
                now_wall = self._now_wall()
                created_dt = datetime.fromtimestamp(now_wall, tz=UTC)
                expire_dt = datetime.fromtimestamp(now_wall + ttl, tz=UTC)
                col.document(self._doc_id(key)).set(
                    {
                        "key": key,
                        "payload": dict(value),
                        "created_at": created_dt,
                        "expire_at": expire_dt,
                        "expires_at_epoch": now_wall + ttl,
                    }
                )
            except Exception as exc:  # noqa: BLE001
                log.debug(
                    "durable_store firestore set degraded (%s): %s",
                    self._collection_name,
                    type(exc).__name__,
                )

    def _active_client(self) -> Any | None:
        if self._explicit_client is not None:
            return self._explicit_client
        return self._lazy_client

    def pop(self, key: str) -> dict[str, Any] | None:
        local_val = self._fallback.pop(key)
        col = self._collection()
        if col is not None:
            try:
                doc_ref = col.document(self._doc_id(key))
                client = self._active_client()
                tx_factory = getattr(client, "transaction", None)
                if callable(tx_factory):
                    from google.cloud import firestore  # noqa: PLC0415

                    @firestore.transactional
                    def _pop_in_txn(transaction: Any) -> dict[str, Any] | None:
                        snap = doc_ref.get(transaction=transaction)
                        if not getattr(snap, "exists", False):
                            return None
                        data = snap.to_dict() or {}
                        transaction.delete(doc_ref)
                        return data

                    data = _pop_in_txn(tx_factory())
                    if data is None:
                        return None
                else:
                    snap = doc_ref.get()
                    if not getattr(snap, "exists", False):
                        return None
                    data = snap.to_dict() or {}
                    doc_ref.delete()
                now_wall = self._now_wall()
                if self._is_expired(data, now_wall):
                    return None
                payload = data.get("payload")
                if not isinstance(payload, Mapping):
                    return None
                return dict(payload)
            except Exception as exc:  # noqa: BLE001
                log.debug(
                    "durable_store firestore pop degraded (%s): %s",
                    self._collection_name,
                    type(exc).__name__,
                )
                return local_val
        return local_val

    async def aget(self, key: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self.get, key)

    async def aset(self, key: str, value: Mapping[str, Any], *, ttl_s: float | None = None) -> None:
        await asyncio.to_thread(self.set, key, value, ttl_s=ttl_s)

    async def apop(self, key: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self.pop, key)

    async def adelete(self, key: str) -> bool:
        return await asyncio.to_thread(self.delete, key)

    async def alist_values(self, *, limit: int = 100) -> list[tuple[str, dict[str, Any]]]:
        return await asyncio.to_thread(self.list_values, limit=limit)

    def delete(self, key: str) -> bool:
        removed = self._fallback.delete(key)
        col = self._collection()
        if col is not None:
            try:
                doc_ref = col.document(self._doc_id(key))
                snap = doc_ref.get()
                existed = bool(getattr(snap, "exists", False))
                if existed:
                    doc_ref.delete()
                return existed or removed
            except Exception as exc:  # noqa: BLE001
                log.debug(
                    "durable_store firestore delete degraded (%s): %s",
                    self._collection_name,
                    type(exc).__name__,
                )
        return removed

    def list_values(self, *, limit: int = 100) -> list[tuple[str, dict[str, Any]]]:
        cap = max(1, int(limit))
        col = self._collection()
        if col is not None:
            try:
                now_wall = self._now_wall()
                rows: list[tuple[float, str, dict[str, Any]]] = []
                for snap in col.stream():
                    data = snap.to_dict() or {}
                    if self._is_expired(data, now_wall):
                        continue
                    key = data.get("key")
                    payload = data.get("payload")
                    if not isinstance(key, str) or not isinstance(payload, Mapping):
                        continue
                    created = data.get("created_at")
                    if isinstance(created, datetime):
                        created_epoch = (
                            created.replace(tzinfo=UTC).timestamp()
                            if created.tzinfo is None
                            else created.timestamp()
                        )
                    else:
                        created_epoch = 0.0
                    rows.append((created_epoch, key, dict(payload)))
                rows.sort(key=lambda item: item[0], reverse=True)
                return [(k, p) for _, k, p in rows[:cap]]
            except Exception as exc:  # noqa: BLE001
                log.debug(
                    "durable_store firestore list_values degraded (%s): %s",
                    self._collection_name,
                    type(exc).__name__,
                )
        return self._fallback.list_values(limit=cap)

    def clear(self) -> None:
        """Clear the local mirror without deleting shared remote documents."""
        self._fallback.clear()

    def __len__(self) -> int:
        return len(self._fallback)


def build_ttl_store(
    namespace: str,
    *,
    max_items: int = 512,
    default_ttl_s: float = 600.0,
    firestore_client: Any = None,
    use_firestore: bool | None = None,
    wall_clock: Callable[[], float] | None = None,
    mono_clock: Callable[[], float] | None = None,
) -> DurableTTLStore:
    """Build a :class:`DurableTTLStore` for ``namespace``.

    Uses :class:`FirestoreTTLStore` when an explicit ``firestore_client`` is
    supplied or when Firestore is configured outside ``local`` mode; otherwise
    returns a :class:`MemoryTTLStore`.
    """
    if firestore_client is not None:
        return FirestoreTTLStore(
            namespace,
            max_items=max_items,
            default_ttl_s=default_ttl_s,
            client=firestore_client,
            wall_clock=wall_clock,
            mono_clock=mono_clock,
        )
    if use_firestore is False:
        return MemoryTTLStore(max_items=max_items, default_ttl_s=default_ttl_s, clock=mono_clock)
    if use_firestore is True:
        return FirestoreTTLStore(
            namespace,
            max_items=max_items,
            default_ttl_s=default_ttl_s,
            wall_clock=wall_clock,
            mono_clock=mono_clock,
        )
    try:
        settings = get_settings()
        if not getattr(settings, "is_local", True) and getattr(settings, "has_firestore", False):
            return FirestoreTTLStore(
                namespace,
                max_items=max_items,
                default_ttl_s=default_ttl_s,
                wall_clock=wall_clock,
                mono_clock=mono_clock,
            )
    except Exception:  # noqa: BLE001
        pass
    return MemoryTTLStore(max_items=max_items, default_ttl_s=default_ttl_s, clock=mono_clock)
