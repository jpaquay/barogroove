"""Regression & feature tests for Wave 1A: Sky/Sonic/Arc physics, continuity, lookahead & oracle."""

from __future__ import annotations

import asyncio
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

_BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.almanac.memory_store import MemoryAlmanac  # noqa: E402
from app.config import Settings  # noqa: E402
from app.contracts import (  # noqa: E402
    SKY_DIMS,
    SONIC_DIMS,
    Coordinates,
    ForgeRequest,
    GenreCorridor,
    Playlist,
    ScoredTrack,
    SinkResult,
    SkyVector,
    SonicVector,
    TasteVector,
    Track,
    WeatherObservation,
    WeatherWindow,
)
from app.forge.arc import (  # noqa: E402
    ARC_TUNING,
    choose_shape,
    continuity_cost,
    sample_curve,
    score_shapes,
    shape_playlist,
    track_intensity,
)
from app.forge.candidates import POOL_TUNING, ensure_estimate, gather_candidates  # noqa: E402
from app.forge.engine import PlaylistForge, _with_degraded  # noqa: E402
from app.identity import ANONYMOUS_USER_ID  # noqa: E402
from app.lastfm.client import (  # noqa: E402
    LastfmArtist,
    LastfmArtistPage,
    LastfmTag,
    LastfmTrack,
    LastfmTrackPage,
)
from app.lastfm.offline import OfflineOracle  # noqa: E402
from app.lastfm.oracle import LastfmOracle  # noqa: E402
from app.sinks.m3u import M3USink  # noqa: E402
from app.sky.extract import (  # noqa: E402
    DAYLIGHT_DELTA_FULL_S,
    extract_forecast_lookahead,
    extract_sky_vector,
)
from app.sky.fixtures import FixtureWeatherSource  # noqa: E402
from app.sky.open_meteo import OpenMeteoSource  # noqa: E402
from app.sonic.corridors import get_corridor  # noqa: E402
from app.sonic.matrix import apply_transfer, explain_transfer  # noqa: E402
from app.sonic.rationale import (  # noqa: E402
    DAYLIGHT_DELTA_SPAN_S,
    _precip_mm_per_hour,
    _pressure_trend_hpa,
    _sun_elevation_deg,
    build_rationale,
)
from app.sonic.themes import get_theme  # noqa: E402

# ---------------------------------------------------------------------------
# 1. Squall arc revival
# ---------------------------------------------------------------------------


def test_squall_arc_activates_for_disturbed_sky() -> None:
    disturbed = SkyVector(
        pressure_trend_6h=-0.25,
        gust_variance=0.92,
        precip_intensity=0.88,
        golden_hour_proximity=0.0,
    )
    scores = score_shapes(disturbed)
    assert scores["squall"] > 0.7
    shape, reason = choose_shape(disturbed)
    assert shape.id == "squall"
    assert "two fronts" in reason.lower()


def test_squall_arc_stays_zero_in_calm_air() -> None:
    calm = SkyVector(pressure_trend_6h=0.0, gust_variance=0.0, precip_intensity=0.0)
    scores = score_shapes(calm)
    assert scores["squall"] == 0.0
    shape, _ = choose_shape(calm)
    assert shape.id == "plateau"


# ---------------------------------------------------------------------------
# 2. 2-opt continuity-aware DJ sequencing
# ---------------------------------------------------------------------------


def _scored_track(idx: int, vec: SonicVector, score: float = 0.8) -> ScoredTrack:
    return ScoredTrack(
        track=Track(title=f"Track {idx}", artist=f"Artist {idx}", tags=["ambient"], estimated=vec),
        score=score,
        sonic_distance=0.1,
        taste_affinity=0.5,
        corridor_fit=0.8,
        novelty=0.5,
        why="test",
    )


def test_continuity_2opt_reduces_adjacent_jumps_and_preserves_curve_tolerance() -> None:
    """2-opt polish reduces tempo/timbral jumps while respecting intensity curve tolerance."""
    sky = SkyVector(pressure_trend_6h=0.0)  # plateau
    # Build tracks with similar intensities (~0.50) so macro intensity sort orders them
    # arbitrarily by key, alternating between slow/warm and fast/cold profiles.
    specs = [
        SonicVector(
            valence=0.20, energy=0.30, tempo=0.20, acousticness=0.85, density=0.30, grit=0.10, spatiality=0.80
        ),
        SonicVector(
            valence=0.85, energy=0.44, tempo=0.80, acousticness=0.10, density=0.40, grit=0.70, spatiality=0.20
        ),
        SonicVector(
            valence=0.15, energy=0.66, tempo=0.18, acousticness=0.88, density=0.45, grit=0.15, spatiality=0.85
        ),
        SonicVector(
            valence=0.82, energy=0.42, tempo=0.82, acousticness=0.12, density=0.42, grit=0.68, spatiality=0.22
        ),
        SonicVector(
            valence=0.18, energy=0.68, tempo=0.22, acousticness=0.82, density=0.44, grit=0.12, spatiality=0.82
        ),
        SonicVector(
            valence=0.80, energy=0.40, tempo=0.78, acousticness=0.15, density=0.46, grit=0.65, spatiality=0.25
        ),
        SonicVector(
            valence=0.22, energy=0.64, tempo=0.24, acousticness=0.80, density=0.46, grit=0.18, spatiality=0.78
        ),
        SonicVector(
            valence=0.78, energy=0.46, tempo=0.76, acousticness=0.18, density=0.44, grit=0.62, spatiality=0.28
        ),
        SonicVector(
            valence=0.25, energy=0.55, tempo=0.30, acousticness=0.75, density=0.40, grit=0.20, spatiality=0.75
        ),
        SonicVector(
            valence=0.50, energy=0.40, tempo=0.45, acousticness=0.50, density=0.40, grit=0.30, spatiality=0.50
        ),
    ]
    tracks = [_scored_track(i, vec) for i, vec in enumerate(specs)]

    # Pure macro intensity-matched order (without 2-opt)
    shape, _ = choose_shape(sky)
    curve = sample_curve(shape, len(tracks))
    order = sorted(range(len(tracks)), key=lambda i: (track_intensity(tracks[i]), tracks[i].track.key))
    slots = sorted(range(len(tracks)), key=lambda i: (curve[i], i))
    raw_placed: list[ScoredTrack | None] = [None] * len(tracks)
    for rank, slot in enumerate(slots):
        raw_placed[slot] = tracks[order[rank]]
    raw_ordered = [t for t in raw_placed if t is not None]
    raw_cost = continuity_cost(raw_ordered)

    polished_1, _, _ = shape_playlist(tracks, sky=sky)
    polished_2, _, _ = shape_playlist(tracks, sky=sky)

    # Deterministic across calls
    assert [t.track.key for t in polished_1] == [t.track.key for t in polished_2]
    # Strictly lower transition roughness
    polished_cost = continuity_cost(polished_1)
    assert polished_cost < raw_cost
    # Opener & closer remain pinned
    assert polished_1[0].track.key == raw_ordered[0].track.key
    assert polished_1[-1].track.key == raw_ordered[-1].track.key
    # Every track stays within curve intensity tolerance (or no worse than raw placement)
    tol = ARC_TUNING["continuity_intensity_tolerance"]
    for i, st in enumerate(polished_1):
        raw_err = abs(track_intensity(raw_ordered[i]) - curve[i])
        new_err = abs(track_intensity(st) - curve[i])
        assert new_err <= max(tol, raw_err) + 1e-6


# ---------------------------------------------------------------------------
# 3. "Storm Approaching" Forecast Lookahead
# ---------------------------------------------------------------------------


def _window_with_forecast(
    *,
    now_p: float,
    p_3h: float | None,
    p_6h: float | None,
) -> tuple[WeatherWindow, datetime]:
    coords = Coordinates(latitude=50.85, longitude=4.35, label="Brussels")
    ref = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)
    history: list[WeatherObservation] = []
    # 24h past steady at now_p
    for h in range(-24, 1):
        history.append(
            WeatherObservation(
                time=ref + timedelta(hours=h),
                temperature_2m=12.0,
                apparent_temperature=11.0,
                surface_pressure=now_p,
                pressure_msl=now_p,
                cloud_cover=50.0,
                precipitation=0.0,
                wind_gusts_10m=14.0,
                relative_humidity_2m=72.0,
            )
        )
    if p_3h is not None:
        history.append(
            WeatherObservation(
                time=ref + timedelta(hours=3),
                temperature_2m=11.0,
                apparent_temperature=10.0,
                surface_pressure=p_3h,
                pressure_msl=p_3h,
                cloud_cover=70.0,
                precipitation=0.2,
                wind_gusts_10m=20.0,
                relative_humidity_2m=78.0,
            )
        )
    if p_6h is not None:
        history.append(
            WeatherObservation(
                time=ref + timedelta(hours=6),
                temperature_2m=10.0,
                apparent_temperature=8.5,
                surface_pressure=p_6h,
                pressure_msl=p_6h,
                cloud_cover=90.0,
                precipitation=1.5,
                wind_gusts_10m=30.0,
                relative_humidity_2m=88.0,
            )
        )
    win = WeatherWindow(
        coordinates=coords,
        generated_at=ref,
        now=history[24],
        history=history,
        daylight_seconds=38000.0,
        daylight_seconds_yesterday=38200.0,
    )
    return win, ref


def test_forecast_lookahead_front_approaching_clearing_and_steady() -> None:
    win_front, ref = _window_with_forecast(now_p=1015.0, p_3h=1012.5, p_6h=1009.5)
    look_front = extract_forecast_lookahead(win_front, ref)
    assert look_front.classification == "front_approaching"
    assert look_front.pressure_slope_3h == pytest.approx(-2.5)
    assert look_front.pressure_slope_6h == pytest.approx(-5.5)
    assert look_front.horizon_hours == 6
    assert set(look_front.projected_sonic_delta.keys()) == set(SONIC_DIMS)
    assert look_front.projected_sonic_delta["valence"] < 0.0
    assert "storm approaching" in look_front.note.lower()

    win_ridge, ref = _window_with_forecast(now_p=1008.0, p_3h=1010.2, p_6h=1012.8)
    look_ridge = extract_forecast_lookahead(win_ridge, ref)
    assert look_ridge.classification == "clearing_ridge"
    assert look_ridge.pressure_slope_6h == pytest.approx(4.8)
    assert look_ridge.projected_sonic_delta["valence"] > 0.0

    win_steady, ref = _window_with_forecast(now_p=1013.0, p_3h=1013.2, p_6h=1013.4)
    look_steady = extract_forecast_lookahead(win_steady, ref)
    assert look_steady.classification == "steady"

    win_no_tail, ref = _window_with_forecast(now_p=1013.0, p_3h=None, p_6h=None)
    look_none = extract_forecast_lookahead(win_no_tail, ref)
    assert look_none.classification == "steady"
    assert look_none.horizon_hours == 0

    # SkyVector contract remains strictly 9-dim
    sky = extract_sky_vector(win_front, at=ref)
    assert len(sky.as_array()) == len(SKY_DIMS) == 9


@pytest.mark.asyncio
async def test_open_meteo_requests_two_forecast_days(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def _fake_get_json(
        url: str, *, service: str, params: dict[str, Any], settings: Any
    ) -> dict[str, Any]:
        captured.update(params)
        return {"hourly": {"time": []}, "daily": {"time": []}}

    monkeypatch.setattr("app.sky.open_meteo.get_json", _fake_get_json)
    src = OpenMeteoSource(settings=Settings(weather_offline=False))
    await src._fetch(Coordinates(latitude=50.85, longitude=4.35))
    assert captured["forecast_days"] == 2


# ---------------------------------------------------------------------------
# 4. Rationale numeric faithfulness & raw transfer explanation with nudge
# ---------------------------------------------------------------------------


def test_rationale_inverse_scales_match_extract_py() -> None:
    coords = Coordinates(latitude=50.85, longitude=4.35, label="Brussels")
    ref = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)
    history = [
        WeatherObservation(
            time=ref - timedelta(hours=h),
            temperature_2m=12.0,
            apparent_temperature=11.0,
            surface_pressure=1010.0 + (6.0 if h >= 6 else 0.0),
            pressure_msl=1010.0 + (6.0 if h >= 6 else 0.0),
            cloud_cover=80.0,
            precipitation=2.0 if h == 0 else 0.0,
            wind_gusts_10m=18.0,
            relative_humidity_2m=82.0,
        )
        for h in range(24, -1, -1)
    ]
    win = WeatherWindow(
        coordinates=coords,
        generated_at=ref,
        now=history[-1],
        history=history,
        daylight_seconds=38000.0,
        daylight_seconds_yesterday=38290.0,
    )
    sky = extract_sky_vector(win, at=ref)

    # Pressure trend inverse matches -6.0 hPa exactly
    assert _pressure_trend_hpa(sky.pressure_trend_6h) == pytest.approx(6.0, abs=0.1)
    # Precip inverse matches 2.0 mm/h exactly and 10.0 mm/h at saturation
    assert _precip_mm_per_hour(sky.precip_intensity) == pytest.approx(2.0, abs=0.1)
    assert _precip_mm_per_hour(1.0) == pytest.approx(10.0, abs=0.1)
    # Sun elevation matches -18 deg night and +75 deg day scales
    assert _sun_elevation_deg(-1.0) == pytest.approx(18.0)
    assert _sun_elevation_deg(1.0) == pytest.approx(75.0)
    # Daylight delta span matches extract.py
    assert DAYLIGHT_DELTA_SPAN_S == DAYLIGHT_DELTA_FULL_S == 290.0

    # Body pressure number matches sky.notes ("pressure fell 6.0 hPa in 6h")
    theme = get_theme("petrichor")
    corridor = get_corridor("any")
    sonic = apply_transfer(sky)
    rat = build_rationale(sky=sky, sonic=sonic, theme=theme, corridor=corridor)
    assert any("6.0 hPa" in n for n in sky.notes)
    matches = re.findall(r"(\d+\.\d+) hPa", rat.body)
    assert matches and float(matches[0]) == pytest.approx(6.0, abs=0.1)


def test_rationale_passes_nudge_and_raw_transfer_to_explain_transfer() -> None:
    sky = SkyVector(pressure_trend_6h=-0.7, cloud_depth=0.6)
    theme = get_theme("petrichor")
    corridor = get_corridor("drone")
    nudge = [[0.0] * len(SONIC_DIMS) for _ in SKY_DIMS]
    # Strongly boost pressure_trend_6h -> spatiality via user nudge
    nudge[0][SONIC_DIMS.index("spatiality")] = -0.50

    # Pass a heavily corridor-shifted final sonic vector; rationale should still
    # explain the raw sky+nudge transfer rather than the corridor-distorted vector.
    distorted_final = SonicVector.neutral()
    rat = build_rationale(
        sky=sky,
        sonic=distorted_final,
        theme=theme,
        corridor=corridor,
        nudge=nudge,
    )
    expected_top = explain_transfer(sky, apply_transfer(sky, nudge=nudge), top_n=1, nudge=nudge)[0]
    assert expected_top[1] == "spatiality"
    assert "reverb" in rat.body.lower()


# ---------------------------------------------------------------------------
# 5. LastfmOracle & forge/candidates.py fixes
# ---------------------------------------------------------------------------


class _FakeLastfmClient:
    def __init__(self) -> None:
        self.taste_calls: list[str] = []
        self.tag_calls: list[str] = []

    async def map_bounded(self, factories: list[Any]) -> list[Any]:
        out = []
        for fn in factories:
            try:
                out.append(await fn())
            except Exception as exc:  # noqa: BLE001
                out.append(exc)
        return out

    async def user_get_top_artists(self, handle: str, *, period: str, limit: int) -> LastfmArtistPage:
        self.taste_calls.append(f"{handle}:{period}")
        return LastfmArtistPage(
            artists=[LastfmArtist(name=f"Artist-{handle}", playcount=500)],
        )

    async def user_get_top_tracks(self, handle: str, *, period: str, limit: int) -> LastfmTrackPage:
        return LastfmTrackPage(
            tracks=[LastfmTrack(name=f"Track-{handle}", artist=f"Artist-{handle}")],
        )

    async def artist_get_top_tags(self, artist: str) -> list[LastfmTag]:
        return [LastfmTag(name="shoegaze", count=100)]

    async def artist_get_similar(self, artist: str, *, limit: int) -> list[LastfmArtist]:
        await asyncio.sleep(0.01)
        return [LastfmArtist(name=f"Sim-{artist}", match=0.8)]

    async def artist_get_top_tracks(self, artist: str, *, limit: int) -> list[LastfmTrack]:
        return [LastfmTrack(name=f"Top-{artist}", artist=artist)]

    async def track_get_similar(self, artist: str, track: str, *, limit: int) -> list[LastfmTrack]:
        return [LastfmTrack(name=f"SimTrack-{track}", artist=f"SimArtist-{artist}", match=0.7)]

    async def tag_get_top_tracks(self, tag: str, *, limit: int) -> list[LastfmTrack]:
        self.tag_calls.append(tag)
        await asyncio.sleep(0.01)
        return [LastfmTrack(name=f"TagTrack-{tag}", artist=f"TagArtist-{tag}")]


@pytest.mark.asyncio
async def test_lastfm_oracle_artist_names_not_passed_to_tag_affinity_and_context_isolated_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Artist/track streams do not pass artist names to tag_affinity and notes do not race."""
    client = _FakeLastfmClient()
    oracle = LastfmOracle(client=client, cache_max_size=2)  # type: ignore[arg-type]

    seen_affinity_inputs: list[list[str]] = []
    from app.lastfm import oracle as oracle_mod

    real_tag_affinity = oracle_mod.tag_affinity

    def _spy_affinity(a: Any, b: Any) -> float:
        seen_affinity_inputs.append(list(a))
        return real_tag_affinity(a, b)

    monkeypatch.setattr(oracle_mod, "tag_affinity", _spy_affinity)

    corridor = get_corridor("shoegaze")
    taste_a = TasteVector(
        centroid=SonicVector.neutral(),
        spread=SonicVector.neutral(),
        top_tags={"shoegaze": 1.0},
        top_artists=["AlphaBand"],
        scrobble_count=400,
        confidence=0.8,
        source="lastfm",
    )
    taste_b = TasteVector(
        centroid=SonicVector.neutral(),
        spread=SonicVector.neutral(),
        top_tags={"ambient": 1.0},
        top_artists=["BetaBand"],
        scrobble_count=400,
        confidence=0.8,
        source="lastfm",
    )

    async def _run_req(taste: TasteVector, seed: str) -> tuple[list[Track], dict[str, Any]]:
        tracks = await oracle.candidates(taste=taste, seed_tags=[seed], corridor=corridor, limit=20)
        return tracks, oracle.notes

    (tracks_a, notes_a), (tracks_b, notes_b) = await asyncio.gather(
        _run_req(taste_a, "rain"),
        _run_req(taste_b, "fog"),
    )

    # Artist names must never have been passed into tag_affinity()
    for inputs in seen_affinity_inputs:
        for item in inputs:
            assert not item.startswith("Sim-")
            assert not item.startswith("SimArtist-")

    # Each concurrent request's notes match ONLY its own returned tracks (no race)
    assert set(notes_a.keys()) == {t.key for t in tracks_a}
    assert set(notes_b.keys()) == {t.key for t in tracks_b}
    assert any("AlphaBand" in n.seed for n in notes_a.values())
    assert not any("BetaBand" in n.seed for n in notes_a.values())
    assert any("BetaBand" in n.seed for n in notes_b.values())
    assert not any("AlphaBand" in n.seed for n in notes_b.values())

    # Artist/track stream candidates get neutral corridor_fit 0.5 (not crushed to 0.0)
    artist_notes = [n for n in notes_a.values() if n.provenance.startswith("artist-similar")]
    assert artist_notes and all(n.corridor_fit == pytest.approx(0.5) for n in artist_notes)


@pytest.mark.asyncio
async def test_lastfm_oracle_taste_cache_lru_eviction() -> None:
    client = _FakeLastfmClient()
    oracle = LastfmOracle(client=client, cache_max_size=2)  # type: ignore[arg-type]

    await oracle.taste_vector("alice")
    await oracle.taste_vector("bob")
    # Touch alice so bob becomes LRU
    await oracle.taste_vector("alice")
    # Adding charlie must evict bob, keeping alice & charlie
    await oracle.taste_vector("charlie")

    assert list(oracle._taste_cache.keys()) == ["alice", "charlie"]
    assert len(oracle._taste_cache) == 2


@pytest.mark.asyncio
async def test_ensure_estimate_ignores_via_provenance_tags() -> None:
    oracle = OfflineOracle()
    tagless_with_via = Track(
        title="Unknown Cut",
        artist="Mystery Artist",
        tags=["via:artist-similar-h1"],
        estimated=None,
    )
    # Without allow_neutral, must NOT stamp as quality_from_tags (0.62)
    assert await ensure_estimate(oracle, tagless_with_via, allow_neutral=False) is None

    # Under starvation, gets quality_neutral (0.15), never 0.62
    filled = await ensure_estimate(oracle, tagless_with_via, allow_neutral=True)
    assert filled is not None
    _, quality = filled
    assert quality == pytest.approx(POOL_TUNING["quality_neutral"])
    assert quality < POOL_TUNING["quality_from_tags"]


@pytest.mark.asyncio
async def test_phase2_deduplicates_corridor_tag_fanout() -> None:
    """Phase 2 passes corridor.tags only on the first chunk, preventing N-fold corridor queries."""
    recorded_corridor_tags: list[list[str]] = []

    class _SpyOracle:
        name = "spy"

        def estimate_from_tags(self, tags: Any) -> SonicVector:
            return SonicVector.neutral()

        async def taste_vector(self, handle: str) -> TasteVector:
            return TasteVector.empty()

        async def candidates(
            self,
            *,
            taste: TasteVector,
            seed_tags: list[str],
            corridor: GenreCorridor,
            limit: int = 400,
        ) -> list[Track]:
            recorded_corridor_tags.append(list(corridor.tags))
            return [
                Track(
                    title=f"T-{seed_tags[0]}",
                    artist="Band",
                    tags=list(seed_tags),
                    estimated=SonicVector.neutral(),
                )
            ]

    theme = get_theme("petrichor")
    corridor = get_corridor("post-punk")
    assert len(theme.seed_tags) > 3  # guarantees >= 2 chunks

    await gather_candidates(
        oracle=_SpyOracle(),  # type: ignore[arg-type]
        theme=theme,
        corridor=corridor,
        taste=None,
        limit=100,
    )
    assert len(recorded_corridor_tags) >= 2
    # Only the first chunk carries the corridor's tag list; subsequent chunks do not fan out again
    assert recorded_corridor_tags[0] == list(corridor.tags)
    assert all(tags == [] for tags in recorded_corridor_tags[1:])


# ---------------------------------------------------------------------------
# 6. PlaylistForge engine fixes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_forge_anonymous_user_id_corridor_aliases_and_no_double_penalty() -> None:
    almanac = MemoryAlmanac()
    forge = PlaylistForge(
        settings=Settings(weather_offline=True),
        weather=FixtureWeatherSource(),
        oracle=OfflineOracle(),
        sinks=[M3USink()],
        almanac=almanac,
    )

    # 1. Valid corridor alias "jazz" -> "spiritual-jazz" with NO unknown corridor degradation
    # 2. Unauthenticated user_id=None -> ANONYMOUS_USER_ID (never "demo")
    req_jazz = ForgeRequest(
        coordinates=Coordinates(latitude=50.85, longitude=4.35, label="Brussels"),
        genre_id="jazz",
        length=6,
        seed=42,
        user_id=None,
    )
    res_jazz = await forge.forge(req_jazz)
    assert res_jazz.user_id == ANONYMOUS_USER_ID
    assert res_jazz.user_id != "demo"
    assert res_jazz.playlist.genre_id == "spiritual-jazz"
    assert not any("unknown corridor" in d.lower() for d in res_jazz.degraded)

    # Valid alias "post punk" -> "post-punk" with NO unknown corridor degradation
    req_pp = ForgeRequest(
        coordinates=Coordinates(latitude=50.85, longitude=4.35, label="Brussels"),
        genre_id="post punk",
        length=6,
        seed=42,
    )
    res_pp = await forge.forge(req_pp)
    assert res_pp.playlist.genre_id == "post-punk"
    assert not any("unknown corridor" in d.lower() for d in res_pp.degraded)

    # Unknown corridor "krautrok" IS logged
    req_bad = ForgeRequest(
        coordinates=Coordinates(latitude=50.85, longitude=4.35, label="Brussels"),
        genre_id="krautrok",
        length=6,
        seed=42,
    )
    res_bad = await forge.forge(req_bad)
    assert res_bad.playlist.genre_id == "any"
    assert any("unknown corridor 'krautrok'" in d for d in res_bad.degraded)

    # Confidence penalty is not double-counted by _with_degraded when no new degradations arrive
    base_rat = res_bad.playlist.rationale
    restamped = _with_degraded(base_rat, list(res_bad.degraded), already_counted=len(res_bad.degraded))
    assert restamped.confidence == pytest.approx(base_rat.confidence)


@pytest.mark.asyncio
async def test_forge_stamps_sink_degradations_before_almanac_record() -> None:
    recorded_playlists: list[Playlist] = []

    class _CapturingAlmanac(MemoryAlmanac):
        async def record_forge(self, playlist: Playlist) -> str:
            recorded_playlists.append(playlist.model_copy(deep=True))
            return await super().record_forge(playlist)

    class _FailingSink:
        kind = "spotify"

        async def write(self, playlist: Playlist, *, user_id: str | None = None) -> SinkResult:
            return SinkResult(
                kind="spotify",
                ok=False,
                requested=len(playlist.tracks),
                matched=0,
                message="spotify token expired",
            )

    forge = PlaylistForge(
        settings=Settings(weather_offline=True),
        weather=FixtureWeatherSource(),
        oracle=OfflineOracle(),
        sinks=[_FailingSink()],
        almanac=_CapturingAlmanac(),
    )
    req = ForgeRequest(
        coordinates=Coordinates(latitude=50.85, longitude=4.35, label="Brussels"),
        sink="spotify",
        length=6,
        seed=99,
    )
    res = await forge.forge(req)
    assert recorded_playlists, "almanac.record_forge should have been called"
    stored_degraded = recorded_playlists[0].rationale.degraded
    assert any("spotify" in d.lower() or "sink" in d.lower() for d in stored_degraded)
    assert stored_degraded == res.playlist.rationale.degraded
