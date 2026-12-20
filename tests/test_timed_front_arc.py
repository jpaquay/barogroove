"""Tests for BG-W5B: 'Play Into the Front' timed setlists & front_eta_min peak alignment."""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

_BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.almanac.memory_store import MemoryAlmanac  # noqa: E402
from app.config import Settings  # noqa: E402
from app.contracts import (  # noqa: E402
    Coordinates,
    ForgeRequest,
    ScoredTrack,
    SkyVector,
    SonicVector,
    Track,
    WeatherObservation,
    WeatherWindow,
)
from app.forge.arc import (  # noqa: E402
    ARC_SHAPES,
    PEAK_FRACTION_MAX,
    PEAK_FRACTION_MIN,
    choose_shape,
    compute_peak_fraction,
    continuity_cost,
    sample_curve,
    shape_playlist,
    track_intensity,
)
from app.forge.engine import (  # noqa: E402
    PlaylistForge,
    _derive_front_eta_min,
    _fit_tracks_to_duration,
)
from app.lastfm.offline import OfflineOracle  # noqa: E402
from app.sinks.m3u import M3USink  # noqa: E402
from app.sky.fixtures import FixtureWeatherSource  # noqa: E402

BRUSSELS = Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels")
FIXED_AT = datetime(2026, 10, 18, 16, 0, tzinfo=UTC)


class _StaticWeatherSource:
    """Deterministic WeatherSource returning a pre-built WeatherWindow."""

    def __init__(self, window: WeatherWindow) -> None:
        self._window = window

    async def window(self, coordinates: Coordinates, at: datetime | None = None) -> WeatherWindow:
        return self._window


def _build_forge(weather: Any | None = None) -> PlaylistForge:
    return PlaylistForge(
        settings=Settings(weather_offline=True),
        weather=weather if weather is not None else FixtureWeatherSource(),
        oracle=OfflineOracle(),
        sinks=[M3USink()],
        almanac=MemoryAlmanac(),
    )


def _scored_track(
    idx: int, vec: SonicVector, *, duration_ms: int | None = 220_000, score: float = 0.8
) -> ScoredTrack:
    return ScoredTrack(
        track=Track(
            title=f"Track {idx}",
            artist=f"Artist {idx}",
            duration_ms=duration_ms,
            tags=["ambient"],
            estimated=vec,
        ),
        score=score,
        sonic_distance=0.1,
        taste_affinity=0.5,
        corridor_fit=0.8,
        novelty=0.5,
        why="test",
    )


def _window_with_front_rain(
    *,
    ref: datetime,
    rain_eta_min: int,
    now_p: float = 1015.0,
    p_3h: float = 1012.0,
    p_6h: float = 1008.5,
    sunset: datetime | None = None,
) -> WeatherWindow:
    history: list[WeatherObservation] = []
    for h in range(-24, 1):
        history.append(
            WeatherObservation(
                time=ref + timedelta(hours=h),
                temperature_2m=12.0,
                apparent_temperature=11.0,
                surface_pressure=now_p,
                pressure_msl=now_p,
                cloud_cover=55.0,
                precipitation=0.0,
                wind_gusts_10m=15.0,
                relative_humidity_2m=74.0,
            )
        )
    # Rain band arrives at rain_eta_min
    history.append(
        WeatherObservation(
            time=ref + timedelta(minutes=rain_eta_min),
            temperature_2m=11.0,
            apparent_temperature=10.0,
            surface_pressure=now_p - 1.2,
            pressure_msl=now_p - 1.2,
            cloud_cover=88.0,
            precipitation=1.8,
            wind_gusts_10m=28.0,
            relative_humidity_2m=88.0,
        )
    )
    history.append(
        WeatherObservation(
            time=ref + timedelta(hours=3),
            temperature_2m=10.5,
            apparent_temperature=9.5,
            surface_pressure=p_3h,
            pressure_msl=p_3h,
            cloud_cover=92.0,
            precipitation=2.2,
            wind_gusts_10m=32.0,
            relative_humidity_2m=90.0,
        )
    )
    history.append(
        WeatherObservation(
            time=ref + timedelta(hours=6),
            temperature_2m=9.5,
            apparent_temperature=8.0,
            surface_pressure=p_6h,
            pressure_msl=p_6h,
            cloud_cover=95.0,
            precipitation=2.8,
            wind_gusts_10m=36.0,
            relative_humidity_2m=92.0,
        )
    )
    return WeatherWindow(
        coordinates=BRUSSELS,
        generated_at=ref,
        now=history[24],
        history=history,
        sunset=sunset,
        daylight_seconds=38_000.0,
        daylight_seconds_yesterday=38_200.0,
    )


def _window_steady_with_sunset(*, ref: datetime, sunset_eta_min: int) -> WeatherWindow:
    history = [
        WeatherObservation(
            time=ref + timedelta(hours=h),
            temperature_2m=15.0,
            apparent_temperature=15.0,
            surface_pressure=1016.0,
            pressure_msl=1016.0,
            cloud_cover=25.0,
            precipitation=0.0,
            wind_gusts_10m=10.0,
            relative_humidity_2m=60.0,
        )
        for h in range(-24, 7)
    ]
    return WeatherWindow(
        coordinates=BRUSSELS,
        generated_at=ref,
        now=history[24],
        history=history,
        sunset=ref + timedelta(minutes=sunset_eta_min),
        daylight_seconds=38_000.0,
        daylight_seconds_yesterday=38_100.0,
    )


# ---------------------------------------------------------------------------
# 1. Contract validation
# ---------------------------------------------------------------------------


def test_forge_request_timed_fields_defaults_and_bounds() -> None:
    req = ForgeRequest()
    assert req.duration_min is None
    assert req.front_eta_min is None

    req_min = ForgeRequest(duration_min=15, front_eta_min=0)
    assert req_min.duration_min == 15
    assert req_min.front_eta_min == 0

    req_max = ForgeRequest(duration_min=180, front_eta_min=180)
    assert req_max.duration_min == 180
    assert req_max.front_eta_min == 180

    with pytest.raises(ValidationError):
        ForgeRequest(duration_min=14)
    with pytest.raises(ValidationError):
        ForgeRequest(duration_min=181)
    with pytest.raises(ValidationError):
        ForgeRequest(front_eta_min=-1)
    with pytest.raises(ValidationError):
        ForgeRequest(front_eta_min=181)


# ---------------------------------------------------------------------------
# 2. Arc peak anchoring & 2-opt continuity preservation
# ---------------------------------------------------------------------------


def test_compute_peak_fraction_clamps_to_012_090() -> None:
    assert compute_peak_fraction(0, 60) == pytest.approx(PEAK_FRACTION_MIN)
    assert compute_peak_fraction(3, 60) == pytest.approx(PEAK_FRACTION_MIN)
    assert compute_peak_fraction(30, 60) == pytest.approx(0.50)
    assert compute_peak_fraction(55, 60) == pytest.approx(PEAK_FRACTION_MAX)
    assert compute_peak_fraction(180, 60) == pytest.approx(PEAK_FRACTION_MAX)


@pytest.mark.parametrize("shape_id", list(ARC_SHAPES.keys()))
@pytest.mark.parametrize("target_frac", [0.12, 0.30, 0.55, 0.78, 0.90])
def test_sample_curve_anchors_peak_for_all_shapes(shape_id: str, target_frac: float) -> None:
    shape = ARC_SHAPES[shape_id]
    n = 16
    curve = sample_curve(shape, n, target_peak_fraction=target_frac)
    assert len(curve) == n
    peak_i = min(range(1, n - 1), key=lambda i: (-curve[i], i))
    expected_i = max(1, min(n - 2, round(target_frac * (n - 1))))
    assert peak_i == expected_i


def test_anchored_peak_preserves_2opt_bpm_continuity() -> None:
    """Anchoring the peak preserves deterministic 2-opt BPM continuity polish."""
    sky = SkyVector(pressure_trend_6h=0.0)  # plateau (default peak at 0.62)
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
    target_frac = compute_peak_fraction(48, 60)  # 0.80 (shifted from plateau's 0.62)

    shape, _ = choose_shape(sky)
    curve = sample_curve(shape, len(tracks), target_peak_fraction=target_frac)
    order = sorted(range(len(tracks)), key=lambda i: (track_intensity(tracks[i]), tracks[i].track.key))
    slots = sorted(range(len(tracks)), key=lambda i: (curve[i], i))
    raw_placed: list[ScoredTrack | None] = [None] * len(tracks)
    for rank, slot in enumerate(slots):
        raw_placed[slot] = tracks[order[rank]]
    raw_ordered = [t for t in raw_placed if t is not None]
    raw_cost = continuity_cost(raw_ordered)

    polished, _, _ = shape_playlist(tracks, sky=sky, target_peak_fraction=target_frac)
    assert continuity_cost(polished) < raw_cost
    peak_tracks = [t for t in polished if t.role == "peak"]
    assert len(peak_tracks) == 1
    expected_peak_i = round(target_frac * (len(tracks) - 1))
    assert peak_tracks[0].position == expected_peak_i


# ---------------------------------------------------------------------------
# 3. Dynamic duration sizing (±5% tolerance)
# ---------------------------------------------------------------------------


def test_fit_tracks_to_duration_hits_tolerance_and_handles_missing_durations() -> None:
    vec = SonicVector.neutral()
    # Varied durations between 2.5 and 5.0 minutes
    durations_s = [245, 190, 260, 210, 175, 295, 225, 200, 160, 280, 230, 185]
    diverse = [_scored_track(i, vec, duration_ms=d * 1000) for i, d in enumerate(durations_s)]

    for target_min in (15, 25, 35):
        target_ms = target_min * 60_000
        fitted = _fit_tracks_to_duration(diverse, target_ms=target_ms)
        total_ms = sum(t.track.duration_ms or 0 for t in fitted)
        rel_err = abs(total_ms - target_ms) / target_ms
        assert rel_err <= 0.05, f"target={target_min}m got {total_ms / 60_000:.2f}m (err={rel_err:.3f})"

    # Missing duration_ms falls back cleanly without infinite loop
    unknown_dur = [_scored_track(i, vec, duration_ms=None) for i in range(20)]
    fitted_unknown = _fit_tracks_to_duration(unknown_dur, target_ms=30 * 60_000)
    assert 6 <= len(fitted_unknown) <= 10


@pytest.mark.parametrize("duration_min", [20, 45, 75])
def test_forge_duration_min_lands_within_5_percent(duration_min: int) -> None:
    forge = _build_forge()
    req = ForgeRequest(
        coordinates=BRUSSELS,
        duration_min=duration_min,
        seed=42,
        at=FIXED_AT,
        sink="none",
    )
    res = asyncio.run(forge.forge(req))
    target_ms = duration_min * 60_000
    actual_ms = res.playlist.duration_ms
    rel_err = abs(actual_ms - target_ms) / target_ms
    assert rel_err <= 0.05, f"duration_min={duration_min}: got {actual_ms / 60_000:.2f}m (err={rel_err:.3f})"
    assert f"{duration_min}m" in res.playlist.rationale.headline


# ---------------------------------------------------------------------------
# 4. Peak timestamp alignment (explicit front_eta_min & forecast lookahead)
# ---------------------------------------------------------------------------


def test_explicit_front_eta_min_aligns_peak_timestamp() -> None:
    forge = _build_forge()

    early_res = asyncio.run(
        forge.forge(
            ForgeRequest(
                coordinates=BRUSSELS,
                duration_min=60,
                front_eta_min=15,
                seed=77,
                at=FIXED_AT,
                sink="none",
            )
        )
    )
    late_res = asyncio.run(
        forge.forge(
            ForgeRequest(
                coordinates=BRUSSELS,
                duration_min=60,
                front_eta_min=48,
                seed=77,
                at=FIXED_AT,
                sink="none",
            )
        )
    )

    def _peak_midpoint_min(res: Any) -> tuple[int, float]:
        tracks = res.playlist.tracks
        peak_i = next(i for i, t in enumerate(tracks) if t.role == "peak")
        before_ms = sum(t.track.duration_ms or 0 for t in tracks[:peak_i])
        peak_ms = tracks[peak_i].track.duration_ms or 0
        return peak_i, (before_ms + 0.5 * peak_ms) / 60_000.0

    early_i, early_min = _peak_midpoint_min(early_res)
    late_i, late_min = _peak_midpoint_min(late_res)

    assert early_i < late_i
    assert abs(early_min - 15.0) <= 6.5, f"early peak landed at {early_min:.1f}m (expected ~15m)"
    assert abs(late_min - 48.0) <= 6.5, f"late peak landed at {late_min:.1f}m (expected ~48m)"

    assert "+15m" in early_res.playlist.rationale.headline
    assert "+48m" in late_res.playlist.rationale.headline
    assert any("timed alignment" in m.lower() for m in early_res.playlist.rationale.sonic_moves)
    assert any("timed alignment" in m.lower() for m in late_res.playlist.rationale.sonic_moves)


def test_front_eta_min_derived_from_forecast_lookahead_and_sunset() -> None:
    # 1. Incoming rain band at +30 min in a 60 min set
    win_rain = _window_with_front_rain(ref=FIXED_AT, rain_eta_min=30)
    eta, label = _derive_front_eta_min(win_rain, FIXED_AT, duration_min=60)
    assert eta == 30
    assert label == "incoming rain band"

    forge_rain = _build_forge(weather=_StaticWeatherSource(win_rain))
    res_rain = asyncio.run(
        forge_rain.forge(
            ForgeRequest(
                coordinates=BRUSSELS,
                duration_min=60,
                seed=99,
                at=FIXED_AT,
                sink="none",
            )
        )
    )
    tracks = res_rain.playlist.tracks
    peak_i = next(i for i, t in enumerate(tracks) if t.role == "peak")
    expected_i = round(compute_peak_fraction(30, 60) * (len(tracks) - 1))
    assert peak_i == expected_i
    assert "+30m" in res_rain.playlist.rationale.headline
    assert "rain band" in res_rain.playlist.rationale.headline.lower()
    assert any("rain band" in m.lower() for m in res_rain.playlist.rationale.sonic_moves)

    # 2. Steady sky with sunset at +42 min in a 60 min set
    win_sunset = _window_steady_with_sunset(ref=FIXED_AT, sunset_eta_min=42)
    eta_s, label_s = _derive_front_eta_min(win_sunset, FIXED_AT, duration_min=60)
    assert eta_s == 42
    assert label_s == "sunset"

    forge_sunset = _build_forge(weather=_StaticWeatherSource(win_sunset))
    res_sunset = asyncio.run(
        forge_sunset.forge(
            ForgeRequest(
                coordinates=BRUSSELS,
                duration_min=60,
                seed=99,
                at=FIXED_AT,
                sink="none",
            )
        )
    )
    tracks_s = res_sunset.playlist.tracks
    peak_s = next(i for i, t in enumerate(tracks_s) if t.role == "peak")
    expected_s = round(compute_peak_fraction(42, 60) * (len(tracks_s) - 1))
    assert peak_s == expected_s
    assert "sunset" in res_sunset.playlist.rationale.headline.lower()


def test_front_eta_min_without_duration_min_anchors_against_actual_duration() -> None:
    forge = _build_forge()
    res = asyncio.run(
        forge.forge(
            ForgeRequest(
                coordinates=BRUSSELS,
                length=14,
                front_eta_min=20,
                seed=55,
                at=FIXED_AT,
                sink="none",
            )
        )
    )
    assert len(res.playlist.tracks) == 14
    assert "+20m" in res.playlist.rationale.headline
    assert any("timed alignment" in m.lower() for m in res.playlist.rationale.sonic_moves)


# ---------------------------------------------------------------------------
# 5. Backwards compatibility & determinism when new fields are omitted
# ---------------------------------------------------------------------------


def test_existing_forge_callers_without_timed_fields_remain_deterministic_and_unchanged() -> None:
    forge = _build_forge()
    req = ForgeRequest(
        coordinates=BRUSSELS,
        length=12,
        seed=1958,
        at=FIXED_AT,
        sink="none",
    )
    r1 = asyncio.run(forge.forge(req))
    r2 = asyncio.run(forge.forge(req))

    assert r1.playlist.id == r2.playlist.id
    assert len(r1.playlist.tracks) == 12
    assert [t.track.key for t in r1.playlist.tracks] == [t.track.key for t in r2.playlist.tracks]
    assert [t.role for t in r1.playlist.tracks] == [t.role for t in r2.playlist.tracks]
    assert r1.playlist.rationale.headline == r2.playlist.rationale.headline
    assert r1.playlist.rationale.sonic_moves == r2.playlist.rationale.sonic_moves
    # No timed-alignment text leaks into legacy callers
    assert "timed alignment" not in " ".join(r1.playlist.rationale.sonic_moves).lower()
    assert "timed set" not in r1.playlist.rationale.headline.lower()
    assert "peak at +" not in r1.playlist.rationale.headline.lower()


# ---------------------------------------------------------------------------
# 6. HTTP route integration (POST /api/forge & GET /api/forge/demo)
# ---------------------------------------------------------------------------


def test_http_forge_and_demo_accept_and_validate_timed_fields(client: Any) -> None:
    resp = client.post(
        "/api/forge",
        json={
            "lat": 50.8503,
            "lon": 4.3517,
            "duration_min": 40,
            "front_eta_min": 24,
            "seed": 101,
            "sink": "none",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    playlist = body["playlist"]
    total_ms = sum(t["track"].get("duration_ms") or 0 for t in playlist["tracks"])
    assert abs(total_ms - 40 * 60_000) / (40 * 60_000) <= 0.05
    assert "+24m" in playlist["rationale"]["headline"]

    # Out-of-range validation -> 422
    bad_dur = client.post("/api/forge", json={"duration_min": 10, "sink": "none"})
    assert bad_dur.status_code == 422
    bad_eta = client.post("/api/forge", json={"front_eta_min": 200, "sink": "none"})
    assert bad_eta.status_code == 422

    # Demo endpoint accepts timed params
    demo_resp = client.get("/api/forge/demo?duration_min=30&front_eta_min=18")
    assert demo_resp.status_code == 200
    demo_pl = demo_resp.json()["playlist"]
    assert "+18m" in demo_pl["rationale"]["headline"]
