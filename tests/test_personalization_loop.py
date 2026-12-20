"""Offline unit & regression tests for Wave 2A (BG-W2A):
- Production Ridge Regression personalization loop in ``FirestoreAlmanac``
- Live ``retrospective.py`` execution via ``/api/almanac/retrospective``
- Threadpool offloading of blocking sync handlers in ``routes/almanac.py``
- Admin/local gating on ``POST /api/almanac/scrobbles/cache/clear``
- Creative feature: ``GET /api/almanac/nudge-diff`` ("Your Sky vs. Base Physics")
"""

from __future__ import annotations

import asyncio
import math
import types
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.almanac import firestore_store as fs_mod
from backend.app.almanac.firestore_store import (
    REFIT_INTERVAL,
    FirestoreAlmanac,
    feedback_event_from_row,
    should_trigger_refit,
)
from backend.app.almanac.learning import MIN_SAMPLES, build_nudge_diff
from backend.app.almanac.memory_store import MemoryAlmanac
from backend.app.almanac.models import FeedbackEvent, ForgeRecord
from backend.app.almanac.retrospective import build_retrospective, retrospective_for
from backend.app.contracts import (
    SKY_DIMS,
    SONIC_DIMS,
    Playlist,
    Rationale,
    ScoredTrack,
    SkyVector,
    SonicVector,
    Track,
)
from backend.app.firebase.auth import AuthUser
from backend.app.routes import almanac as almanac_routes
from backend.app.sonic.matrix import TRANSFER_MATRIX

EPOCH = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _sonic(**overrides: float) -> SonicVector:
    base = {d: 0.5 for d in SONIC_DIMS}
    base.update(overrides)
    return SonicVector(**base)


def _make_playlist(
    pid: str,
    *,
    user_id: str,
    sky: SkyVector,
    sonic_target: SonicVector,
    tracks: list[Track],
    created_at: datetime,
    theme_id: str = "gale-warning",
    genre_id: str = "ambient",
) -> Playlist:
    return Playlist(
        id=pid,
        title=f"Forge {pid}",
        subtitle="",
        tracks=[ScoredTrack(track=t, score=1.0 - 0.01 * i, position=i) for i, t in enumerate(tracks)],
        sky=sky,
        sonic_target=sonic_target,
        theme_id=theme_id,
        genre_id=genre_id,
        rationale=Rationale(headline="", body=""),
        created_at=created_at,
        user_id=user_id,
    )


class _FakeRepos:
    """In-memory stand-in for ``build_repositories()`` so ``FirestoreAlmanac``
    runs completely offline with deterministic persistence and call counters."""

    def __init__(self) -> None:
        self.forge_docs: dict[str, dict[str, Any]] = {}
        self.feedback_docs: list[dict[str, Any]] = []
        self.nudge_docs: dict[str, dict[str, Any]] = {}
        self.put_delta_calls: list[dict[str, Any]] = []

        self.forges = _FakeForgeRepo(self)
        self.feedback = _FakeFeedbackRepo(self)
        self.nudges = _FakeNudgeRepo(self)
        self.users = _FakeUserRepo()

    async def healthcheck(self) -> dict[str, Any]:
        return {"reachable": True, "detail": "fake"}


class _FakeUserRepo:
    async def upsert_profile(self, *args: Any, **kwargs: Any) -> bool:
        return True


class _FakeForgeRepo:
    def __init__(self, parent: _FakeRepos) -> None:
        self._p = parent

    async def create(self, playlist: Playlist, *, public: bool = False) -> str:
        doc = playlist.model_dump(mode="python")
        doc["public"] = public
        self._p.forge_docs[playlist.id] = doc
        return playlist.id

    async def get(self, playlist_id: str) -> dict[str, Any] | None:
        doc = self._p.forge_docs.get(playlist_id)
        return dict(doc) if doc is not None else None

    async def list_for_user(self, user_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        rows = [dict(d) for d in self._p.forge_docs.values() if d.get("user_id") == user_id]
        rows.sort(key=lambda d: d.get("created_at") or EPOCH, reverse=True)
        return rows[:limit]


class _FakeFeedbackRepo:
    def __init__(self, parent: _FakeRepos) -> None:
        self._p = parent

    async def record(
        self,
        *,
        user_id: str,
        playlist_id: str,
        track_key: str,
        signal: str,
        snapshot: dict[str, Any] | None = None,
        **extra: Any,
    ) -> bool:
        if signal not in {"loved", "skipped"}:
            return False
        doc: dict[str, Any] = {
            "user_id": user_id,
            "playlist_id": playlist_id,
            "track_key": track_key,
            "signal": signal,
            "created_at": EPOCH + timedelta(minutes=len(self._p.feedback_docs) + 1),
        }
        if snapshot:
            doc.update(snapshot)
        self._p.feedback_docs.append(doc)
        return True

    async def for_user(self, user_id: str, *, limit: int = 500) -> list[dict[str, Any]]:
        rows = [dict(d) for d in self._p.feedback_docs if d.get("user_id") == user_id]
        rows.sort(key=lambda d: d.get("created_at") or EPOCH, reverse=True)
        return rows[:limit]


class _FakeNudgeRepo:
    def __init__(self, parent: _FakeRepos) -> None:
        self._p = parent

    async def get_delta(self, user_id: str) -> list[list[float]] | None:
        doc = self._p.nudge_docs.get(user_id)
        if not doc:
            return None
        return [list(row) for row in doc["delta"]]

    async def get_meta(self, user_id: str) -> dict[str, Any] | None:
        doc = self._p.nudge_docs.get(user_id)
        if not doc:
            return None
        return {
            "user_id": user_id,
            "matrix_version": doc["matrix_version"],
            "sample_count": doc["sample_count"],
            "updated_at": doc["updated_at"],
        }

    async def put_delta(
        self,
        user_id: str,
        delta: list[list[float]],
        *,
        sample_count: int,
        matrix_version: int = 1,
    ) -> bool:
        entry = {
            "user_id": user_id,
            "delta": [list(row) for row in delta],
            "sample_count": sample_count,
            "matrix_version": matrix_version,
            "updated_at": datetime.now(UTC),
        }
        self._p.nudge_docs[user_id] = entry
        self._p.put_delta_calls.append({"user_id": user_id, "sample_count": sample_count})
        return True


def _build_barometer_playlists(user_id: str, count: int) -> list[Playlist]:
    """Generate playlists where loved tracks strongly correlate valence with pressure_trend_6h."""
    playlists: list[Playlist] = []
    for i in range(count):
        falling = i % 2 == 0
        trend = -0.85 if falling else 0.85
        sky = SkyVector(
            pressure_trend_6h=trend,
            pressure_norm_deviation=-0.3 if falling else 0.3,
            cloud_depth=0.45,
            observed_at=EPOCH + timedelta(hours=6 * i),
        )
        loved_val = 0.5 + 0.45 * trend
        loved_track = Track(
            title=f"Kept {i}",
            artist="Barometer Quartet",
            tags=["ambient", "rain"],
            estimated=_sonic(valence=loved_val),
        )
        skipped_track = Track(
            title=f"Skipped {i}",
            artist="Wrong Weather",
            tags=["pop"],
            estimated=_sonic(valence=0.5 - 0.45 * trend),
        )
        playlists.append(
            _make_playlist(
                f"{user_id}-baro-{i:03d}",
                user_id=user_id,
                sky=sky,
                sonic_target=_sonic(),
                tracks=[loved_track, skipped_track],
                created_at=EPOCH + timedelta(hours=6 * i),
            )
        )
    return playlists


def _build_multi_region_playlists(user_id: str, per_region: int = 4) -> list[Playlist]:
    region_specs = {
        "deluge": (
            dict(precip_intensity=0.88, cloud_depth=0.82, pressure_trend_6h=-0.2),
            _sonic(valence=0.22, energy=0.28, spatiality=0.84, acousticness=0.72),
            "Lapsley",
        ),
        "collapsing_barometer": (
            dict(pressure_trend_6h=-0.8, pressure_norm_deviation=-0.4),
            _sonic(valence=0.18, energy=0.35, grit=0.78, density=0.7),
            "Godspeed",
        ),
        "first_frost": (
            dict(
                temp_norm_deviation=-0.72,
                cloud_depth=0.08,
                pressure_norm_deviation=0.62,
                precip_intensity=0.0,
            ),
            _sonic(valence=0.4, acousticness=0.9, density=0.2, tempo=0.25),
            "Arvo Part",
        ),
        "golden_hour": (
            dict(golden_hour_proximity=0.9, sun_elevation=0.14),
            _sonic(valence=0.78, energy=0.6, spatiality=0.7),
            "Khruangbin",
        ),
    }
    playlists: list[Playlist] = []
    idx = 0
    for rid, (sky_kw, sig, artist) in region_specs.items():
        for k in range(per_region):
            created = EPOCH + timedelta(days=3 * idx)
            kept = Track(title=f"{rid}-anthem", artist=artist, tags=[rid], estimated=sig)
            filler = Track(
                title=f"{rid}-filler-{k}", artist="Session Band", tags=["filler"], estimated=_sonic()
            )
            playlists.append(
                _make_playlist(
                    f"{user_id}-{rid}-{k}",
                    user_id=user_id,
                    sky=SkyVector(**sky_kw, observed_at=created),
                    sonic_target=sig,
                    tracks=[kept, filler],
                    created_at=created,
                    theme_id=f"theme-{rid}",
                )
            )
            idx += 1
    return playlists


def _make_test_app(
    store: Any,
    *,
    environment: str = "local",
    override_user: AuthUser | None = None,
) -> FastAPI:
    app = FastAPI()
    app.state.settings = types.SimpleNamespace(environment=environment)
    app.include_router(almanac_routes.router)
    if override_user is not None:
        app.dependency_overrides[almanac_routes._resolve_user] = lambda: override_user
    return app


# ===========================================================================
# 1. FirestoreAlmanac Personalization Loop
# ===========================================================================


def test_should_trigger_refit_thresholds() -> None:
    for n in range(0, MIN_SAMPLES):
        assert not should_trigger_refit(n, 0)
    assert should_trigger_refit(MIN_SAMPLES, 0)
    for n in range(MIN_SAMPLES + 1, MIN_SAMPLES + REFIT_INTERVAL):
        assert not should_trigger_refit(n, MIN_SAMPLES)
    assert should_trigger_refit(MIN_SAMPLES + REFIT_INTERVAL, MIN_SAMPLES)
    assert should_trigger_refit(MIN_SAMPLES + REFIT_INTERVAL + 3, MIN_SAMPLES)


def test_feedback_event_from_row_handles_enriched_and_legacy_rows() -> None:
    legacy = {
        "user_id": "u-legacy",
        "playlist_id": "p-1",
        "track_key": "artist::song",
        "signal": "loved",
        "created_at": EPOCH,
        "skyVector": None,
        "sonicTarget": None,
        "trackSonic": None,
    }
    ev = feedback_event_from_row(legacy)
    assert ev is not None
    assert ev.user_id == "u-legacy"
    assert ev.signal == "loved"
    assert not ev.trainable()

    enriched = {
        "user_id": "u-rich",
        "playlist_id": "p-2",
        "track_key": "artist::song2",
        "signal": "skipped",
        "created_at": EPOCH,
        "skyVector": SkyVector(pressure_trend_6h=-0.8).model_dump(mode="python"),
        "sonicTarget": _sonic().model_dump(mode="python"),
        "trackSonic": _sonic(valence=0.9).model_dump(mode="python"),
    }
    ev2 = feedback_event_from_row(enriched)
    assert ev2 is not None
    assert ev2.trainable()
    assert math.isclose(ev2.sky.pressure_trend_6h, -0.8, abs_tol=1e-6)
    assert ev2.track_sonic is not None
    assert math.isclose(ev2.track_sonic.valence, 0.9, abs_tol=1e-6)

    assert (
        feedback_event_from_row({"user_id": "u", "playlist_id": "p", "track_key": "t", "signal": "bogus"})
        is None
    )


def test_firestore_almanac_snapshots_and_refits_at_min_samples_and_every_5(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fs_mod._PROCESS_FORGE_HISTORY.clear()
    repos = _FakeRepos()
    store = FirestoreAlmanac(types.SimpleNamespace(has_firestore=True), repositories=repos)
    user = "uid-personalize"
    playlists = _build_barometer_playlists(user, 12)

    async def scenario() -> tuple[list[dict[str, Any]], list[list[float]] | None, Any]:
        for pl in playlists:
            await store.record_forge(pl)

        # Signals 1..11: snapshots stored, NO refit triggered yet.
        for i in range(11):
            pl = playlists[i // 2]
            track = pl.tracks[i % 2].track
            sig = "loved" if i % 2 == 0 else "skipped"
            await store.record_feedback(user_id=user, playlist_id=pl.id, track_key=track.key, signal=sig)
        await store.wait_for_refits(user)
        assert repos.put_delta_calls == [], "must not fit below MIN_SAMPLES"

        # Verify snapshot was persisted on the first feedback doc.
        first_doc = repos.feedback_docs[0]
        assert "skyVector" in first_doc
        assert "sonicTarget" in first_doc
        assert first_doc["trackSonic"] is not None

        # Signal 12: crosses MIN_SAMPLES -> triggers fit_nudge() -> put_nudge().
        pl12 = playlists[5]
        await store.record_feedback(
            user_id=user,
            playlist_id=pl12.id,
            track_key=pl12.tracks[1].track.key,
            signal="skipped",
        )
        await store.wait_for_refits(user)
        assert len(repos.put_delta_calls) == 1
        assert repos.put_delta_calls[0]["sample_count"] == 12

        # Signals 13..16 (+1..+4): must NOT refit yet.
        for i in range(12, 16):
            pl = playlists[i // 2]
            track = pl.tracks[i % 2].track
            sig = "loved" if i % 2 == 0 else "skipped"
            await store.record_feedback(user_id=user, playlist_id=pl.id, track_key=track.key, signal=sig)
        await store.wait_for_refits(user)
        assert len(repos.put_delta_calls) == 1, "must wait +5 signals before refitting"

        # Signal 17 (+5): triggers second refit!
        pl17 = playlists[8]
        await store.record_feedback(
            user_id=user,
            playlist_id=pl17.id,
            track_key=pl17.tracks[0].track.key,
            signal="loved",
        )
        await store.wait_for_refits(user)
        assert len(repos.put_delta_calls) == 2
        assert repos.put_delta_calls[1]["sample_count"] == 17

        # Signals 18..21 (+1..+4): no refit; Signal 22 (+5): third refit!
        for i in range(17, 22):
            pl = playlists[i // 2]
            track = pl.tracks[i % 2].track
            sig = "loved" if i % 2 == 0 else "skipped"
            await store.record_feedback(user_id=user, playlist_id=pl.id, track_key=track.key, signal=sig)
        await store.wait_for_refits(user)
        assert len(repos.put_delta_calls) == 3
        assert repos.put_delta_calls[2]["sample_count"] == 22

        matrix = await store.nudge(user)
        doc = await store.nudge_document(user)
        return repos.put_delta_calls, matrix, doc

    calls, matrix, doc = _run(scenario())
    assert len(calls) == 3
    assert matrix is not None
    assert len(matrix) == len(SKY_DIMS)
    assert all(len(r) == len(SONIC_DIMS) for r in matrix)
    # Barometer signal: positive pressure_trend_6h -> higher valence.
    pt_idx = SKY_DIMS.index("pressure_trend_6h")
    val_idx = SONIC_DIMS.index("valence")
    assert matrix[pt_idx][val_idx] > 0.0
    assert doc is not None
    assert doc.samples == 22
    assert len(doc.diagnostics.r2) == len(SONIC_DIMS)
    assert doc.diagnostics.confidence > 0.0


def test_firestore_almanac_snapshot_enforces_tenancy() -> None:
    fs_mod._PROCESS_FORGE_HISTORY.clear()
    repos = _FakeRepos()
    store = FirestoreAlmanac(types.SimpleNamespace(has_firestore=True), repositories=repos)
    alice_pl = _build_barometer_playlists("alice", 1)[0]

    async def scenario() -> None:
        await store.record_forge(alice_pl)
        # Bob submits feedback referencing Alice's playlist_id: must NOT copy Alice's sky/track snapshot.
        await store.record_feedback(
            user_id="bob",
            playlist_id=alice_pl.id,
            track_key=alice_pl.tracks[0].track.key,
            signal="loved",
        )

    _run(scenario())
    assert len(repos.feedback_docs) == 1
    assert repos.feedback_docs[0]["user_id"] == "bob"
    assert repos.feedback_docs[0]["trackSonic"] is None


# ===========================================================================
# 2. Live Retrospectives via /api/almanac/retrospective
# ===========================================================================


def test_coerce_highlights_and_total_read_retrospective_cards_and_forges() -> None:
    playlists = _build_multi_region_playlists("jerome", per_region=4)
    records = [ForgeRecord.from_playlist(p) for p in playlists]
    events = [
        FeedbackEvent.from_forge(
            r,
            user_id="jerome",
            track_key=r.tracks[0].key,
            signal="loved",
            created_at=r.created_at + timedelta(minutes=2),
        )
        for r in records
    ]
    retro = build_retrospective("jerome", records, events)
    assert retro.forges == 16
    assert len(retro.cards) >= 5

    highlights = almanac_routes._coerce_highlights(retro)
    total = almanac_routes._coerce_total(retro)

    assert total == 16
    assert len(highlights) == len(retro.cards)
    keys = {h.key for h in highlights}
    assert {"rain_sound", "falling_barometer", "first_frost", "golden_hour"} <= keys
    assert all(h.label and h.detail for h in highlights)


def test_live_retrospective_endpoint_runs_against_firestore_almanac(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fs_mod._PROCESS_FORGE_HISTORY.clear()
    repos = _FakeRepos()
    store = FirestoreAlmanac(types.SimpleNamespace(has_firestore=True), repositories=repos)
    user = "uid-retro"
    playlists = _build_multi_region_playlists(user, per_region=4)

    async def seed() -> None:
        for pl in playlists:
            await store.record_forge(pl)
            await store.record_feedback(
                user_id=user,
                playlist_id=pl.id,
                track_key=pl.tracks[0].track.key,
                signal="loved",
            )
        await store.wait_for_refits(user)

    _run(seed())

    # Verify _events_for reads feedback_rows() and converts to FeedbackEvent.
    converted_events = _run(almanac_routes._events_for(store, user))
    assert len(converted_events) == 16
    assert all(isinstance(e, FeedbackEvent) for e in converted_events)
    assert all(e.trainable() for e in converted_events)

    # Verify retrospective_for() also works against FirestoreAlmanac.
    direct_retro = _run(retrospective_for(store, user))
    assert not direct_retro.cold_start
    assert direct_retro.forges == 16
    assert len(direct_retro.cards) >= 5

    # Verify HTTP GET /api/almanac/retrospective runs live (degraded=False).
    monkeypatch.setattr(almanac_routes, "_store", lambda: store)
    app = _make_test_app(store, environment="local")
    client = TestClient(app)
    resp = client.get("/api/almanac/retrospective", headers={"X-Barogroove-User": user})
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is False, f"expected live retrospective, got fallback notes={body['notes']}"
    assert body["total_forges"] == 16
    keys = {h["key"] for h in body["highlights"]}
    assert "rain_sound" in keys
    assert "falling_barometer" in keys
    assert "most_loved_artists" in keys
    assert "first_forge" not in keys, "must not fall back to _fallback_retrospective"


# ===========================================================================
# 3. Threadpool Offload & Admin/Local Gate on Cache Clear
# ===========================================================================


def test_blocking_sync_handlers_offload_via_run_in_threadpool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called_funcs: list[str] = []
    real_run_in_threadpool = almanac_routes.run_in_threadpool

    async def spy_threadpool(func: Any, *args: Any, **kwargs: Any) -> Any:
        called_funcs.append(getattr(func, "__name__", repr(func)))
        return await real_run_in_threadpool(func, *args, **kwargs)

    monkeypatch.setattr(almanac_routes, "run_in_threadpool", spy_threadpool)
    store = MemoryAlmanac()
    monkeypatch.setattr(almanac_routes, "_store", lambda: store)

    app = _make_test_app(store, environment="local")
    client = TestClient(app)

    assert client.get("/api/almanac/scrobbles?limit=2").status_code == 200
    assert client.get("/api/almanac/scrobbles/analytics?year_start=2020").status_code == 200
    assert (
        client.post(
            "/api/almanac/playlist-cohort-check",
            json={"input_text": "preset:chanson"},
        ).status_code
        == 200
    )
    assert client.post("/api/almanac/qna/ask", json={"question": "top artists"}).status_code == 200
    assert (
        client.post(
            "/api/almanac/qna/graph-on-demand",
            json={
                "title": "Top artists",
                "subtitle": "Test",
                "chart_type": "bar",
                "rows": [{"artist": "Massive Attack", "plays": 42}],
            },
        ).status_code
        == 200
    )
    stream_resp = client.post("/api/almanac/qna/stream", json={"question": "top artists"})
    assert stream_resp.status_code == 200
    assert "data:" in stream_resp.text

    expected = {
        "search_scrobbles",
        "query_complex_analytics",
        "analyze_playlist_cohort",
        "ask_data_qna",
        "generate_graph_on_demand",
        "_next_sse_chunk",
    }
    assert expected <= set(called_funcs), f"missing threadpool calls: {expected - set(called_funcs)}"


def test_cache_clear_gated_to_admin_or_local(monkeypatch: pytest.MonkeyPatch) -> None:
    store = MemoryAlmanac()
    monkeypatch.setattr(almanac_routes, "_store", lambda: store)

    # 1. Local environment -> allowed (200).
    local_client = TestClient(_make_test_app(store, environment="local"))
    assert local_client.post("/api/almanac/scrobbles/cache/clear").status_code == 200

    # 2. Prod environment with regular authenticated user -> 403 Forbidden.
    regular_user = AuthUser(uid="regular-listener", name="Listener", is_dev=False)
    monkeypatch.setenv("BG_ADMIN_TOKEN", "test-admin-secret-token")
    prod_client = TestClient(_make_test_app(store, environment="prod", override_user=regular_user))
    res_forbidden = prod_client.post("/api/almanac/scrobbles/cache/clear")
    assert res_forbidden.status_code == 403

    # 3. Prod environment with wrong admin token -> 403 Forbidden.
    res_wrong = prod_client.post(
        "/api/almanac/scrobbles/cache/clear",
        headers={"X-Admin-Token": "wrong-token"},
    )
    assert res_wrong.status_code == 403

    # 4. Prod environment with valid admin token -> 200 OK.
    res_admin = prod_client.post(
        "/api/almanac/scrobbles/cache/clear",
        headers={"X-Admin-Token": "test-admin-secret-token"},
    )
    assert res_admin.status_code == 200


# ===========================================================================
# 4. Creative Feature: GET /api/almanac/nudge-diff ("Your Sky vs. Base Physics")
# ===========================================================================


def test_nudge_diff_cold_start_and_active_personalization(monkeypatch: pytest.MonkeyPatch) -> None:
    store = MemoryAlmanac()
    user = "uid-diff-user"
    monkeypatch.setattr(almanac_routes, "_store", lambda: store)
    app = _make_test_app(store, environment="local")
    client = TestClient(app)

    # Cold start: 0 signals -> active=False, delta_matrix all zeros, effective == base.
    r_cold = client.get("/api/almanac/nudge-diff", headers={"X-Barogroove-User": user})
    assert r_cold.status_code == 200
    cold = r_cold.json()
    assert cold["title"] == "Your Sky vs. Base Physics"
    assert cold["user_id"] == user
    assert cold["active"] is False
    assert cold["sample_count"] == 0
    assert cold["min_samples"] == MIN_SAMPLES
    assert cold["samples_until_active"] == MIN_SAMPLES
    assert cold["confidence"] == 0.0
    assert cold["divergences"] == []
    assert len(cold["base_matrix"]) == 9 and all(len(r) == 7 for r in cold["base_matrix"])
    assert len(cold["delta_matrix"]) == 9 and all(all(v == 0.0 for v in r) for r in cold["delta_matrix"])
    assert cold["effective_matrix"] == cold["base_matrix"]

    # Seed 20 barometer feedback signals -> active=True with real divergences!
    playlists = _build_barometer_playlists(user, 10)

    async def seed_feedback() -> None:
        for pl in playlists:
            await store.record_forge(pl)
            await store.record_feedback(
                user_id=user,
                playlist_id=pl.id,
                track_key=pl.tracks[0].track.key,
                signal="loved",
            )
            await store.record_feedback(
                user_id=user,
                playlist_id=pl.id,
                track_key=pl.tracks[1].track.key,
                signal="skipped",
            )

    _run(seed_feedback())

    r_active = client.get("/api/almanac/nudge-diff?top=5", headers={"X-Barogroove-User": user})
    assert r_active.status_code == 200
    active = r_active.json()
    assert active["active"] is True
    assert active["sample_count"] == 20
    assert active["samples_until_active"] == 0
    assert active["confidence"] > 0.0
    assert active["max_abs_delta"] > 0.0
    assert len(active["r2"]) == 7
    assert 1 <= len(active["divergences"]) <= 5
    assert len(active["summary_lines"]) >= 1

    # Verify effective_matrix == base_matrix + delta_matrix elementwise.
    for i in range(9):
        for j in range(7):
            expected = round(active["base_matrix"][i][j] + active["delta_matrix"][i][j], 6)
            assert math.isclose(active["effective_matrix"][i][j], expected, abs_tol=1e-5)

    # Top divergence should reflect pressure_trend_6h -> valence positive lean.
    top_div = active["divergences"][0]
    assert top_div["sky_dim"] == "pressure_trend_6h"
    assert top_div["sonic_dim"] == "valence"
    assert top_div["delta"] > 0.0
    assert top_div["direction"] in {"amplified", "dampened", "reversed", "introduced"}
    assert "base physics" in top_div["summary"]


def test_nudge_diff_works_with_firestore_almanac_and_fails_closed_in_prod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fs_mod._PROCESS_FORGE_HISTORY.clear()
    repos = _FakeRepos()
    store = FirestoreAlmanac(types.SimpleNamespace(has_firestore=True), repositories=repos)
    user = "uid-fs-diff"
    playlists = _build_barometer_playlists(user, 7)

    async def seed() -> None:
        for pl in playlists:
            await store.record_forge(pl)
            await store.record_feedback(
                user_id=user,
                playlist_id=pl.id,
                track_key=pl.tracks[0].track.key,
                signal="loved",
            )
            await store.record_feedback(
                user_id=user,
                playlist_id=pl.id,
                track_key=pl.tracks[1].track.key,
                signal="skipped",
            )
        await store.wait_for_refits(user)

    _run(seed())
    # Simulate cold restart by clearing the in-memory doc cache while Firestore holds the delta.
    store._last_nudge_docs.clear()

    monkeypatch.setattr(almanac_routes, "_store", lambda: store)
    local_client = TestClient(_make_test_app(store, environment="local"))
    res = local_client.get("/api/almanac/nudge-diff", headers={"X-Barogroove-User": user})
    assert res.status_code == 200
    payload = res.json()
    assert payload["active"] is True
    assert payload["sample_count"] >= MIN_SAMPLES
    assert len(payload["divergences"]) >= 1

    # Fail-closed in prod without auth token.
    prod_client = TestClient(_make_test_app(store, environment="prod"))
    res_unauth = prod_client.get("/api/almanac/nudge-diff", headers={"X-Barogroove-User": user})
    assert res_unauth.status_code == 401


def test_build_nudge_diff_pure_helper_classifies_directions() -> None:
    diff_cold = build_nudge_diff(TRANSFER_MATRIX, None, signal_count=4)
    assert diff_cold["active"] is False
    assert diff_cold["sample_count"] == 4
    assert diff_cold["samples_until_active"] == MIN_SAMPLES - 4
