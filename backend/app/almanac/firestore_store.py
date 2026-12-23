"""Firestore-backed :class:`AlmanacStore`.

The almanac is Barogroove's long memory: every forge you have ever made, every
track you loved or skipped, and the small 9x7 correction that turns the generic
sky-to-sound transfer matrix into *yours*.

Scope
-----
This module owns **persistence and document shape**. It does not learn
anything. The ridge regression that turns feedback rows into a 9x7 delta is the
Almanac worker's; :meth:`FirestoreAlmanac.nudge` reads whatever that worker
last wrote and hands it over unchanged.

The delta document contract lives on
:class:`app.firebase.firestore.NudgeRepository` and is reproduced here so the
two workers cannot drift::

    almanac/{uid} = {
      "user_id":        "<uid>",
      "matrix_version": 1,           # bump on any shape change
      "sample_count":   137,         # feedback rows the fit consumed
      "updated_at":     <timestamp>, # tz-aware UTC
      "delta": {"rows": 9, "cols": 7, "values": [ ...63 floats, ROW-MAJOR... ]}
    }

The matrix is flattened because **Firestore rejects nested arrays**. The
repository reshapes it on read, so :meth:`nudge` returns a proper
``list[list[float]]`` of shape 9x7 and callers never see the flattening.

Degradation
-----------
Every method here swallows Firestore failures. ``record_forge`` returns the
playlist id it was given, ``history`` returns ``[]``, ``nudge`` returns
``None``. A dead Firestore should cost you your history sidebar, not your
playlist.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from .learning import MIN_SAMPLES, confidence_for, fit_nudge
from .models import (
    MATRIX_VERSION,
    FeedbackEvent,
    ForgeRecord,
    NudgeDiagnostics,
    NudgeDocument,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..contracts import Playlist

logger = logging.getLogger("barogroove.almanac.firestore")


_PROCESS_FORGE_HISTORY: list[Any] = []

#: Refit cadence after the user crosses ``MIN_SAMPLES`` (12): every +5 signals.
REFIT_INTERVAL: int = 5
#: Upper bound on concurrent background ridge fits in one container.
MAX_CONCURRENT_REFITS: int = 4
#: Hard timeout for a single background refit (fetch + solve + write).
REFIT_TIMEOUT_S: float = 10.0
#: Soft cap on the in-process snapshot cache used to enrich bare feedback rows.
MAX_SNAPSHOT_CACHE: int = 2000

_NON_NONE_EVENT_KEYS: frozenset[str] = frozenset(
    {
        "sky",
        "skyVector",
        "sonic_target",
        "sonicTarget",
        "theme",
        "theme_id",
        "genre",
        "genre_id",
        "track_title",
        "track_artist",
        "track_tags",
        "created_at",
    }
)


def should_trigger_refit(
    signal_count: int,
    last_fit_count: int,
    *,
    min_samples: int = MIN_SAMPLES,
    interval: int = REFIT_INTERVAL,
) -> bool:
    """Return True when a user's feedback count crosses ``min_samples`` or
    has grown by at least ``interval`` signals since the last persisted fit."""
    if signal_count < min_samples:
        return False
    if last_fit_count <= 0:
        return True
    return (signal_count - last_fit_count) >= interval


def feedback_event_from_row(
    row: Any,
    *,
    fallback_user_id: str | None = None,
) -> FeedbackEvent | None:
    """Convert a raw Firestore feedback document into a :class:`FeedbackEvent`.

    Tolerates legacy rows that only recorded ``(user_id, playlist_id, track_key,
    signal, created_at)`` as well as enriched rows containing ``skyVector``,
    ``sonicTarget``, and ``trackSonic`` snapshots.
    """
    if isinstance(row, FeedbackEvent):
        return row
    if not isinstance(row, Mapping):
        return None

    payload: dict[str, Any] = dict(row)
    nested = payload.get("snapshot")
    if isinstance(nested, Mapping):
        for k, v in nested.items():
            payload.setdefault(k, v)

    if not payload.get("user_id") and fallback_user_id:
        payload["user_id"] = fallback_user_id

    signal = payload.get("signal")
    if signal not in {"loved", "skipped"}:
        return None

    # Strip explicit None values for fields that have non-optional defaults on
    # FeedbackEvent so partial/legacy Firestore rows still validate cleanly.
    for key in _NON_NONE_EVENT_KEYS:
        if key in payload and payload[key] is None:
            payload.pop(key, None)

    try:
        return FeedbackEvent.model_validate(payload)
    except Exception as exc:
        logger.debug("feedback row failed validation: %s", exc)
        return None


class FirestoreAlmanac:
    """:class:`AlmanacStore` implementation over Firestore.

    Constructed by the container as ``FirestoreAlmanac(self.settings)`` when
    ``settings.has_firestore`` is true. Construction is free: no client, no
    credentials, no network until the first call.
    """

    def __init__(self, settings: Any, repositories: Any | None = None) -> None:
        self._settings = settings
        if repositories is None:
            # Imported here rather than at module top so this module keeps its
            # promise of importing with no google-cloud packages present.
            from ..firebase.firestore import build_repositories  # noqa: PLC0415

            repositories = build_repositories(settings)
        self._repos = repositories

        # Per-user personalization loop state.
        self._signal_counts: dict[str, int] = {}
        self._last_fit_counts: dict[str, int] = {}
        self._last_nudge_docs: dict[str, NudgeDocument] = {}
        self._snapshot_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._inflight_refits: dict[str, asyncio.Task[None]] = {}
        self._refit_tasks: set[asyncio.Task[None]] = set()
        self._refit_sem_obj: asyncio.Semaphore | None = None
        self._refit_sem_loop: asyncio.AbstractEventLoop | None = None

    def _refit_semaphore(self) -> asyncio.Semaphore:
        """Return a concurrency semaphore bound to the running event loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if self._refit_sem_obj is None or self._refit_sem_loop is not loop:
            self._refit_sem_obj = asyncio.Semaphore(MAX_CONCURRENT_REFITS)
            self._refit_sem_loop = loop
        return self._refit_sem_obj

    # -- AlmanacStore protocol ------------------------------------------

    async def record_forge(self, playlist: Playlist) -> str:
        """Persist a forged playlist and return its id.

        Returns the playlist's own id even when the write failed. The caller is
        handing the user a playlist right now; whether it also made it into the
        almanac is a separate concern and is already in the logs.

        Playlists are created private. Sharing is an explicit later act -- see
        ``ForgeRepository.set_public`` and the ``public`` flag in
        ``firestore.rules``.
        """
        playlist_id = str(getattr(playlist, "id", "") or "")
        _PROCESS_FORGE_HISTORY.insert(0, playlist)
        if len(_PROCESS_FORGE_HISTORY) > 150:
            del _PROCESS_FORGE_HISTORY[150:]

        try:
            stored = await self._repos.forges.create(playlist, public=False)
        except Exception:
            logger.exception("record_forge failed for %s", playlist_id)
            return playlist_id

        if stored is None:
            logger.warning("forge %s was not persisted; continuing degraded", playlist_id)
            return playlist_id

        # Make sure the profile anchor exists. It normally already does -- item
        # 2 of the tenancy rework provisions it at first *authenticated
        # contact*, not here -- but a forge is a write hanging off the profile,
        # so this backstop stays. It routes through the same idempotent
        # ``ensure_profile`` as the auth path, so a user who has already been
        # provisioned in this process costs a set lookup, not a Firestore write.
        user_id = getattr(playlist, "user_id", None)
        if user_id:
            from ..identity import ensure_profile  # noqa: PLC0415

            await ensure_profile(str(user_id), settings=self._settings, repositories=self._repos)
        return stored

    async def record_feedback(
        self,
        *,
        user_id: str,
        playlist_id: str,
        track_key: str,
        signal: str,
    ) -> None:
        """Record one loved/skipped signal with its sky/sonic snapshot and
        schedule a bounded async personalization refit when thresholds are met.

        Fire-and-forget from the caller's perspective: the protocol returns
        ``None`` and a lost thumbs-up is not worth a 500. Unknown signal values
        are rejected and logged without triggering a fit.
        """
        if signal not in {"loved", "skipped"}:
            logger.warning("rejected unknown feedback signal %r for user=%s", signal, user_id)
            return

        record = await self._resolve_forge_record(user_id, playlist_id)
        if record is not None:
            event = FeedbackEvent.from_forge(
                record,
                user_id=user_id,
                track_key=track_key,
                signal=signal,  # type: ignore[arg-type]
            )
        else:
            event = FeedbackEvent(
                user_id=user_id,
                playlist_id=playlist_id,
                track_key=track_key,
                signal=signal,
            )

        ok = await self._persist_feedback(event)
        if not ok:
            logger.warning(
                "feedback not persisted (user=%s playlist=%s signal=%s)",
                user_id,
                playlist_id,
                signal,
            )
            return

        count = await self._advance_signal_count(user_id)
        last_fit = self._last_fit_counts.get(user_id, 0)
        if should_trigger_refit(count, last_fit):
            self._schedule_refit(user_id, count)

    async def wait_for_refits(self, user_id: str | None = None) -> None:
        """Await any in-flight background personalization fits."""
        if user_id is not None:
            task = self._inflight_refits.get(user_id)
            if task is not None and not task.done():
                await asyncio.gather(task, return_exceptions=True)
            return
        pending = [t for t in list(self._refit_tasks) if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def nudge_document(self, user_id: str) -> NudgeDocument | None:
        """Return the full :class:`NudgeDocument` (with diagnostics) when
        personalization is active, or ``None``."""
        cached = self._last_nudge_docs.get(user_id)
        if cached is not None:
            return cached

        matrix = await self.nudge(user_id)
        if matrix is None:
            return None

        meta = await self.nudge_meta(user_id)
        samples = int((meta or {}).get("sample_count", 0) or 0)
        updated_at = (meta or {}).get("updated_at")
        if not isinstance(updated_at, datetime):
            updated_at = datetime.now(UTC)

        # Best-effort diagnostics enrichment from feedback history if available.
        r2: list[float] = []
        mean_r2 = 0.0
        loved = 0
        skipped = 0
        try:
            rows = await self.feedback_rows(user_id, limit=500)
            if rows:
                playlists = await self.history(user_id, limit=200)
                records = [ForgeRecord.from_playlist(p) for p in playlists]
                events = self._rows_to_events(rows, user_id)
                fitted = fit_nudge(records, events)
                if fitted is not None:
                    r2 = list(fitted.diagnostics.r2)
                    mean_r2 = float(fitted.diagnostics.mean_r2)
                    loved = int(fitted.diagnostics.loved)
                    skipped = int(fitted.diagnostics.skipped)
                    if samples <= 0:
                        samples = fitted.samples
        except Exception:
            logger.debug("nudge_document diagnostics enrichment skipped for %s", user_id)

        max_abs = max((abs(v) for row in matrix for v in row), default=0.0)
        doc = NudgeDocument(
            matrix=matrix,
            samples=samples,
            updated_at=updated_at,
            matrix_version=MATRIX_VERSION,
            diagnostics=NudgeDiagnostics(
                r2=r2,
                mean_r2=mean_r2,
                confidence=round(confidence_for(samples), 6),
                max_abs_coefficient=round(max_abs, 9),
                loved=loved,
                skipped=skipped,
            ),
        )
        self._last_nudge_docs[user_id] = doc
        return doc

    async def history(self, user_id: str, limit: int = 50) -> list[Playlist]:
        """The user's past forges, newest first.

        Rows that no longer validate against the current :class:`Playlist`
        model are dropped rather than failing the whole request -- a schema
        change should cost you the oldest entries, not the endpoint.

        An unresolvable caller gets ``[]``. Refusing is the only safe answer:
        substituting a concrete uid here is the defect class the tenancy audit
        was written about.
        """
        playlists: list[Playlist] = []
        seen_ids: set[str] = set()

        if not user_id:
            return []

        try:
            rows = await self._repos.forges.list_for_user(user_id, limit=limit)
            for row in rows:
                playlist = self._to_playlist(row)
                if playlist is not None and playlist.id not in seen_ids:
                    playlists.append(playlist)
                    seen_ids.add(playlist.id)
        except Exception:
            logger.exception("history query failed for %s", user_id)

        # Merge the in-memory buffer so a Daylist forged seconds ago appears
        # immediately, before Firestore's index has propagated.
        #
        # TENANCY (audit finding 1). The buffer is process-global: it holds the
        # last N playlists forged by *anyone* sharing this container. The
        # ownership test is therefore unconditional and exact.
        #
        # What used to be here was:
        #
        #     if pl_uid in {user_id, "demo", None} or not playlists:
        #
        # and every clause of it leaked. ``or not playlists`` short-circuited
        # the ownership test entirely, so any user with an empty Firestore
        # history -- which is *every brand-new user* -- was served the whole
        # process-wide buffer. ``"demo"`` and ``None`` leaked independently:
        # anything forged anonymously, or with no uid stamped, was handed to
        # whoever asked next.
        #
        # An empty history is a legitimate empty history. It is not a reason to
        # show someone else's forges.
        for pl in _PROCESS_FORGE_HISTORY:
            pl_id = getattr(pl, "id", None)
            pl_uid = getattr(pl, "user_id", None)
            if not pl_id or pl_id in seen_ids:
                continue
            if pl_uid != user_id:
                continue
            playlists.append(pl)
            seen_ids.add(pl_id)

        playlists.sort(
            key=lambda p: getattr(p, "created_at", None) or "",
            reverse=True,
        )
        return playlists[:limit]

    async def set_public(self, playlist_id: str, user_id: str, public: bool = True) -> bool:
        """Toggle ``public`` on a persisted forge after verifying ownership."""
        if not playlist_id or not user_id:
            return False
        try:
            return bool(await self._repos.forges.set_public(playlist_id, user_id, bool(public)))
        except Exception:
            logger.exception("set_public failed for %s", playlist_id)
            return False

    async def nudge(self, user_id: str) -> list[list[float]] | None:
        """The stored 9x7 delta for this user's transfer matrix, or ``None``.

        Read-only. This method never fits, never writes, never falls back to a
        computed value. ``None`` means "no personalisation stored" and the
        caller should use the base matrix unchanged -- which is also what it
        means when Firestore is down, on purpose.
        """
        try:
            return await self._repos.nudges.get_delta(user_id)
        except Exception:
            logger.exception("nudge lookup failed for %s", user_id)
            return None

    # -- Extras beyond the protocol --------------------------------------
    #
    # The Almanac worker's learning loop needs a way to write what it fits and
    # to read the training set. Both live here so all Firestore access for the
    # almanac goes through one door.

    async def put_nudge(
        self,
        user_id: str,
        delta: list[list[float]],
        *,
        sample_count: int,
    ) -> bool:
        """Store a freshly fitted 9x7 delta. Called by the learning loop.

        Dimension-checked by the repository; a wrong-shaped fit is refused
        rather than written and discovered later at read time.
        """
        try:
            return await self._repos.nudges.put_delta(user_id, delta, sample_count=sample_count)
        except Exception:
            logger.exception("nudge write failed for %s", user_id)
            return False

    async def nudge_meta(self, user_id: str) -> dict[str, Any] | None:
        """Version, sample count and freshness of the stored delta."""
        try:
            return await self._repos.nudges.get_meta(user_id)
        except Exception:
            logger.exception("nudge meta lookup failed for %s", user_id)
            return None

    async def feedback_rows(self, user_id: str, limit: int = 500) -> list[dict[str, Any]]:
        """Raw feedback documents -- the learning loop's training set."""
        try:
            return await self._repos.feedback.for_user(user_id, limit=limit)
        except Exception:
            logger.exception("feedback query failed for %s", user_id)
            return []

    async def healthcheck(self) -> dict[str, Any]:
        """Reachability report. Never raises."""
        try:
            return await self._repos.healthcheck()
        except Exception as exc:  # noqa: BLE001 - healthcheck never raises
            return {"reachable": False, "detail": f"healthcheck failed: {exc}"}

    # -- Internals --------------------------------------------------------

    async def _resolve_forge_record(self, user_id: str, playlist_id: str) -> ForgeRecord | None:
        """Locate the forge for ``playlist_id`` owned by ``user_id``."""
        if not playlist_id:
            return None

        # Fast path: in-process recent forge buffer (strict ownership check).
        for pl in _PROCESS_FORGE_HISTORY:
            if str(getattr(pl, "id", "")) == playlist_id and getattr(pl, "user_id", None) == user_id:
                try:
                    return ForgeRecord.from_playlist(pl)
                except Exception:
                    break

        forges_repo = getattr(self._repos, "forges", None)
        getter = getattr(forges_repo, "get", None)
        if not callable(getter):
            return None
        try:
            row = await getter(playlist_id)
        except Exception:
            logger.debug("forge lookup failed while snapshotting feedback for %s", playlist_id)
            return None
        if not isinstance(row, Mapping):
            return None
        if row.get("user_id") != user_id:
            return None

        pl = self._to_playlist(dict(row))
        if pl is not None:
            try:
                return ForgeRecord.from_playlist(pl)
            except Exception:
                return None
        try:
            return ForgeRecord.model_validate(dict(row))
        except Exception:
            return None

    async def _persist_feedback(self, event: FeedbackEvent) -> bool:
        """Persist a feedback event along with its ``(sky, sonic_target, track_sonic)``
        snapshot, degrading cleanly across real Firestore and test doubles."""
        snapshot: dict[str, Any] = {
            "skyVector": event.sky.model_dump(mode="python"),
            "sonicTarget": event.sonic_target.model_dump(mode="python"),
            "trackSonic": event.track_sonic.model_dump(mode="python")
            if event.track_sonic is not None
            else None,
            "theme": event.theme_id,
            "genre": event.genre_id,
            "track_title": event.track_title,
            "track_artist": event.track_artist,
            "track_tags": list(event.track_tags),
        }
        cache_key = (event.user_id, event.playlist_id, event.track_key)
        self._snapshot_cache[cache_key] = snapshot
        if len(self._snapshot_cache) > MAX_SNAPSHOT_CACHE:
            oldest = next(iter(self._snapshot_cache))
            self._snapshot_cache.pop(oldest, None)

        feedback_repo = getattr(self._repos, "feedback", None)
        if feedback_repo is None:
            return False

        # Real Firestore repository path: write the full snapshotted document
        # directly to COL_FEEDBACK through the repository's guarded client.
        if callable(getattr(feedback_repo, "_collection", None)):
            try:
                from ..firebase.firestore import (  # noqa: PLC0415
                    COL_FEEDBACK,
                    _guard,
                    clamp_text,
                    firestore_safe,
                    now_utc,
                )

                doc: dict[str, Any] = {
                    "user_id": event.user_id,
                    "playlist_id": event.playlist_id,
                    "track_key": clamp_text(event.track_key, 512),
                    "signal": event.signal,
                    "created_at": now_utc(),
                    **firestore_safe(snapshot),
                }

                async def _op() -> bool:
                    col = await feedback_repo._collection(COL_FEEDBACK)  # noqa: SLF001
                    await col.add(doc)
                    return True

                return bool(await _guard(_op, what="feedback.record", default=False))
            except Exception:
                logger.exception("record_feedback snapshot write failed for user=%s", event.user_id)
                return False

        # Test double / custom repository path: pass snapshot kwargs when
        # accepted, otherwise fall back to the 4-argument contract.
        record_fn = getattr(feedback_repo, "record", None)
        if not callable(record_fn):
            return False
        kwargs: dict[str, Any] = {
            "user_id": event.user_id,
            "playlist_id": event.playlist_id,
            "track_key": event.track_key,
            "signal": event.signal,
        }
        try:
            sig = inspect.signature(record_fn)
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if has_var_kw or "snapshot" in sig.parameters:
                kwargs["snapshot"] = snapshot
            if has_var_kw or "sky" in sig.parameters:
                kwargs["sky"] = snapshot["skyVector"]
            if has_var_kw or "sonic_target" in sig.parameters:
                kwargs["sonic_target"] = snapshot["sonicTarget"]
            if has_var_kw or "track_sonic" in sig.parameters:
                kwargs["track_sonic"] = snapshot["trackSonic"]
        except (TypeError, ValueError):
            pass

        try:
            return bool(await record_fn(**kwargs))
        except Exception:
            logger.exception("record_feedback failed for user=%s", event.user_id)
            return False

    async def _advance_signal_count(self, user_id: str) -> int:
        """Track total signals for ``user_id``, lazily seeding from Firestore
        on first sight in this process."""
        if user_id not in self._signal_counts:
            rows = await self.feedback_rows(user_id, limit=500)
            self._signal_counts[user_id] = max(len(rows), 1)
            meta = await self.nudge_meta(user_id)
            if isinstance(meta, Mapping):
                self._last_fit_counts.setdefault(user_id, int(meta.get("sample_count", 0) or 0))
            else:
                self._last_fit_counts.setdefault(user_id, 0)
        else:
            self._signal_counts[user_id] += 1
        return self._signal_counts[user_id]

    def _schedule_refit(self, user_id: str, trigger_count: int) -> None:
        """Spawn a single bounded async refit task for ``user_id``."""
        existing = self._inflight_refits.get(user_id)
        if existing is not None and not existing.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        task = loop.create_task(
            self._run_refit(user_id, trigger_count),
            name=f"almanac-refit-{user_id}",
        )
        self._inflight_refits[user_id] = task
        self._refit_tasks.add(task)

        def _cleanup(done_task: asyncio.Task[None]) -> None:
            self._refit_tasks.discard(done_task)
            if self._inflight_refits.get(user_id) is done_task:
                self._inflight_refits.pop(user_id, None)

        task.add_done_callback(_cleanup)

    async def _run_refit(self, user_id: str, trigger_count: int) -> None:
        """Bounded concurrency + timeout wrapper around ``_fit_and_persist``."""
        try:
            async with self._refit_semaphore():
                await asyncio.wait_for(
                    self._fit_and_persist(user_id, trigger_count),
                    timeout=REFIT_TIMEOUT_S,
                )
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            logger.warning("personalization refit timed out for user=%s", user_id)
        except Exception:
            logger.exception("personalization refit failed for user=%s", user_id)

    async def _fit_and_persist(self, user_id: str, trigger_count: int) -> None:
        rows = await self.feedback_rows(user_id, limit=500)
        if not rows:
            return
        playlists = await self.history(user_id, limit=200)
        records = [ForgeRecord.from_playlist(p) for p in playlists]
        events = self._rows_to_events(rows, user_id)
        doc = fit_nudge(records, events)
        if doc is None:
            return

        ok = await self.put_nudge(user_id, doc.as_matrix(), sample_count=doc.samples)
        if ok:
            self._last_fit_counts[user_id] = max(trigger_count, len(rows))
            self._last_nudge_docs[user_id] = doc

    def _rows_to_events(self, rows: list[dict[str, Any]], user_id: str) -> list[FeedbackEvent]:
        events: list[FeedbackEvent] = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            enriched: dict[str, Any] = dict(row)
            cache_key = (
                str(enriched.get("user_id") or user_id),
                str(enriched.get("playlist_id") or ""),
                str(enriched.get("track_key") or ""),
            )
            cached = self._snapshot_cache.get(cache_key)
            if cached is not None:
                for k, v in cached.items():
                    if enriched.get(k) is None and v is not None:
                        enriched[k] = v
            ev = feedback_event_from_row(enriched, fallback_user_id=user_id)
            if ev is not None:
                events.append(ev)
        return events

    @staticmethod
    def _to_playlist(row: dict[str, Any]) -> Playlist | None:
        """Rebuild a :class:`Playlist` from a Firestore document.

        Returns ``None`` on validation failure. The bookkeeping keys the
        repository adds (``public``, ``_schema``, ``updated_at``) are not part
        of the model, so they are stripped before validation.
        """
        try:
            from ..contracts import Playlist as _Playlist  # noqa: PLC0415
        except Exception:
            logger.error("contracts.Playlist is not importable; history unavailable")
            return None

        payload = {
            k: v for k, v in row.items() if not k.startswith("_") and k not in {"public", "updated_at"}
        }
        try:
            return _Playlist.model_validate(payload)
        except Exception as exc:
            logger.debug("forge row failed validation: %s", exc)
            return None


__all__ = [
    "FirestoreAlmanac",
    "MAX_CONCURRENT_REFITS",
    "REFIT_INTERVAL",
    "REFIT_TIMEOUT_S",
    "feedback_event_from_row",
    "should_trigger_refit",
]
