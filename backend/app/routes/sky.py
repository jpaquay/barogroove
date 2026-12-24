"""HTTP surface for the SkyVector engine.

Design rule for this router: it must never 500 because the weather is unavailable.
A playlist app that shows an error page when an upstream feed hiccups is worse than
one that says "we cannot read the sky right now" and hands back the neutral vector.
Degradation is reported in the payload, not in the status code.
"""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from ..contracts import (
    SKY_DIMS,
    SONIC_DIMS,
    Coordinates,
    SkyVector,
    SonicVector,
    clamp,
    resolve_theme_id,
)
from ..errors import DegradationLedger, WeatherUnavailable
from ..forge.arc import choose_shape, peak_shift_for, sample_curve
from ..sky.extract import (
    ForecastLookahead,
    extract_forecast_lookahead,
    extract_sky_vector,
    summarise,
)
from ..sky.fixtures import BRUSSELS, SCENARIOS, FixtureWeatherSource, build_window
from ..sky.geocaches import (
    STREET_ART_GEOCACHES,
    StreetArtGeoCache,
    find_nearest_geocache,
    get_geocache,
    pick_random_geocache,
)
from ..sonic.corridors import get_corridor
from ..sonic.matrix import COEFFICIENT_NOTES, apply_transfer, explain_transfer
from ..sonic.rationale import PRESSURE_TREND_KNEE_HPA, build_rationale, short_headline
from ..sonic.target import build_target
from ..sonic.themes import get_theme, suggest_theme

router = APIRouter(prefix="/api/sky", tags=["sky"])

_DEFAULT_LAT: Final[float] = BRUSSELS.latitude
_DEFAULT_LON: Final[float] = BRUSSELS.longitude


def _geocache_dict(gc: StreetArtGeoCache, utc_now: datetime | None = None) -> dict[str, Any]:
    return {
        "id": gc.id,
        "name": gc.name,
        "city": gc.city,
        "country": gc.country,
        "label": gc.label,
        "lat": gc.lat,
        "lon": gc.lon,
        "tz_offset_hours": gc.tz_offset_hours,
        "local_time": gc.local_time_label(utc_now),
        "day_period": gc.day_period(utc_now),
        "artist_highlight": gc.artist_highlight,
        "description": gc.description,
        "vibe_tags": list(gc.vibe_tags),
    }


def _payload(
    vector: SkyVector,
    *,
    source: str,
    ledger: DegradationLedger,
    summary: str | None = None,
    geocache: StreetArtGeoCache | None = None,
) -> dict[str, Any]:
    gc = geocache or (
        find_nearest_geocache(vector.coordinates.latitude, vector.coordinates.longitude)
        if vector.coordinates
        else None
    )
    bounded_trend = clamp(vector.pressure_trend_6h, -0.99, 0.99)
    pressure_delta_6h_hpa = round(math.atanh(bounded_trend) * PRESSURE_TREND_KNEE_HPA, 1)
    return {
        "dims": list(SKY_DIMS),
        "vector": vector.as_dict(),
        "array": vector.as_array(),
        "pressure_delta_6h_hpa": pressure_delta_6h_hpa,
        "temperature_c": vector.temperature_c,
        "summary": summary if summary is not None else summarise(vector),
        "notes": list(vector.notes),
        "observed_at": vector.observed_at.isoformat() if vector.observed_at else None,
        "coordinates": vector.coordinates.model_dump() if vector.coordinates else None,
        "geocache": _geocache_dict(gc) if gc else None,
        "stale": vector.stale,
        "source": source,
        "degraded": not ledger.clean,
        "degradations": ledger.as_list(),
    }


@router.get("/geocaches", summary="Curated World Street-Art Geo-Cache landmarks")
async def list_geocaches(
    random_pick: bool = Query(False, alias="random", description="Return a pseudo-random landmark"),
    exclude_id: str | None = Query(None, description="Optional landmark ID to exclude when random"),
) -> dict[str, Any]:
    now = datetime.now(UTC)
    items = [_geocache_dict(gc, now) for gc in STREET_ART_GEOCACHES]
    picked = pick_random_geocache(exclude_id) if random_pick else STREET_ART_GEOCACHES[0]
    return {
        "count": len(items),
        "selected": _geocache_dict(picked, now),
        "geocaches": items,
        "items": items,
    }


_SIGNED_SKY_DIMS: Final[frozenset[str]] = frozenset(
    {
        "pressure_trend_6h",
        "pressure_norm_deviation",
        "temp_norm_deviation",
        "sun_elevation",
        "daylight_delta",
    }
)


class SkySimulateRequest(BaseModel):
    """Counterfactual 'What-If Sky Lab' slider overrides."""

    sky: dict[str, float] | None = Field(
        default=None,
        description="Optional map of SkyVector dimension overrides.",
    )
    scenario: str | None = Field(
        default=None,
        description="Optional canned fixture scenario to seed baseline sliders before overrides.",
    )
    pressure_trend_6h: float | None = Field(default=None, ge=-1.0, le=1.0)
    pressure_norm_deviation: float | None = Field(default=None, ge=-1.0, le=1.0)
    temp_norm_deviation: float | None = Field(default=None, ge=-1.0, le=1.0)
    sun_elevation: float | None = Field(default=None, ge=-1.0, le=1.0)
    daylight_delta: float | None = Field(default=None, ge=-1.0, le=1.0)
    golden_hour_proximity: float | None = Field(default=None, ge=0.0, le=1.0)
    gust_variance: float | None = Field(default=None, ge=0.0, le=1.0)
    cloud_depth: float | None = Field(default=None, ge=0.0, le=1.0)
    precip_intensity: float | None = Field(default=None, ge=0.0, le=1.0)
    theme_id: str | None = Field(default=None, description="Optional theme lens override.")
    genre_id: str | None = Field(default=None, description="Optional genre corridor override.")
    length: int = Field(default=18, ge=4, le=60, description="Track count for arc curve sampling.")
    location_label: str | None = Field(default=None, max_length=120)


def _clamp_sky_dim(dim: str, value: float) -> float:
    lo = -1.0 if dim in _SIGNED_SKY_DIMS else 0.0
    return clamp(float(value), lo, 1.0)


def build_simulated_sky(request: SkySimulateRequest) -> SkyVector:
    """Assemble a validated SkyVector from optional scenario + dict + flat slider overrides."""
    values: dict[str, float] = {dim: 0.0 for dim in SKY_DIMS}
    coords: Coordinates | None = None
    observed_at: datetime | None = None
    temperature_c: float | None = None

    if request.scenario and request.scenario in SCENARIOS:
        base_vec = extract_sky_vector(build_window(request.scenario))
        values.update(base_vec.as_dict())
        coords = base_vec.coordinates
        observed_at = base_vec.observed_at
        temperature_c = base_vec.temperature_c

    if request.sky:
        for dim, val in request.sky.items():
            if dim in values and isinstance(val, (int, float)):
                values[dim] = _clamp_sky_dim(dim, float(val))
        if not request.scenario:
            temperature_c = None

    for dim in SKY_DIMS:
        override = getattr(request, dim, None)
        if override is not None:
            values[dim] = _clamp_sky_dim(dim, float(override))
            if not request.scenario:
                temperature_c = None

    if request.location_label:
        base_lat = coords.latitude if coords else _DEFAULT_LAT
        base_lon = coords.longitude if coords else _DEFAULT_LON
        coords = Coordinates(latitude=base_lat, longitude=base_lon, label=request.location_label.strip())

    return SkyVector(
        **values,
        coordinates=coords,
        observed_at=observed_at,
        temperature_c=temperature_c,
    )


async def _resolve_window(
    *,
    lat: float,
    lon: float,
    geocache_id: str | None,
    scenario: str | None,
    at: datetime | None,
    ledger: DegradationLedger,
) -> tuple[Any | None, str, StreetArtGeoCache | None, datetime | None]:
    """Resolve coordinates, weather source, and WeatherWindow without raising."""
    matched_gc: StreetArtGeoCache | None = get_geocache(geocache_id)
    if matched_gc is not None:
        lat = matched_gc.lat
        lon = matched_gc.lon
        coords = Coordinates(latitude=lat, longitude=lon, label=matched_gc.label, timezone="auto")
    else:
        coords = Coordinates(latitude=lat, longitude=lon, timezone="auto")
        matched_gc = find_nearest_geocache(lat, lon)

    reference = at.astimezone(UTC) if at and at.tzinfo else at

    if scenario is not None and scenario not in SCENARIOS:
        ledger.note("sky.routes", f"unknown scenario {scenario!r}, falling back to live weather")
        scenario = None

    if scenario is not None:
        source: Any = FixtureWeatherSource(scenario)
    else:
        # Imported lazily: the container wires the whole application together, and a
        # module-level import here would make this router unloadable in isolation
        # (and in tests, which must run with no container and no network).
        try:
            from ..container import get_container

            source = get_container().weather()
        except Exception as exc:
            ledger.note("sky.routes", f"weather source unavailable ({type(exc).__name__})")
            return None, "none", matched_gc, reference

    source_name = getattr(source, "name", "unknown")
    try:
        window = await source.window(coords, reference)
    except WeatherUnavailable as exc:
        ledger.note("sky.routes", f"weather unavailable: {exc}")
        return None, source_name, matched_gc, reference
    except Exception as exc:
        # Anything else is a bug, but a bug must not cost the user their playlist.
        ledger.note("sky.routes", f"weather lookup failed ({type(exc).__name__})")
        return None, source_name, matched_gc, reference

    return window, getattr(window, "source", source_name), matched_gc, reference


@router.get("/vector", summary="Current sky vector for a location or street-art geo-cache")
async def get_sky_vector(
    lat: float = Query(_DEFAULT_LAT, ge=-90.0, le=90.0, description="Latitude, WGS84."),
    lon: float = Query(_DEFAULT_LON, ge=-180.0, le=180.0, description="Longitude, WGS84."),
    geocache_id: str | None = Query(
        None,
        description="Optional street-art geo-cache ID or 'random' to override lat/lon.",
    ),
    scenario: str | None = Query(
        None,
        description="Force a canned fixture scenario instead of live weather.",
    ),
    at: datetime | None = Query(
        None,
        description="Evaluate the sky at this instant instead of now. Mostly for demos.",
    ),
) -> dict[str, Any]:
    ledger = DegradationLedger()
    window, source_name, matched_gc, reference = await _resolve_window(
        lat=lat,
        lon=lon,
        geocache_id=geocache_id,
        scenario=scenario,
        at=at,
        ledger=ledger,
    )
    if window is None:
        return _payload(
            SkyVector.neutral(),
            source=source_name,
            ledger=ledger,
            summary="No sky reading available.",
            geocache=matched_gc,
        )

    vector = extract_sky_vector(window, at=reference, ledger=ledger)
    if matched_gc and vector.coordinates:
        vector = vector.model_copy(
            update={"coordinates": vector.coordinates.model_copy(update={"label": matched_gc.label})}
        )
    return _payload(
        vector,
        source=source_name,
        ledger=ledger,
        geocache=matched_gc,
    )


@router.post("/simulate", summary="What-If Sky Lab counterfactual pure-math simulator")
async def simulate_sky(request: SkySimulateRequest) -> dict[str, Any]:
    """Sub-5ms pure-math counterfactual simulator for interactive SkyVector sliders."""
    t0 = time.perf_counter()
    sky_vec = build_simulated_sky(request)

    suggested_theme, suggested_confidence = suggest_theme(sky_vec)
    if request.theme_id:
        resolved_id = resolve_theme_id(request.theme_id) or request.theme_id
        active_theme = get_theme(resolved_id)
    else:
        active_theme = suggested_theme

    corridor = get_corridor(request.genre_id)
    raw_sonic = apply_transfer(sky_vec)
    sonic, moves = build_target(sky_vec, theme=active_theme, corridor=corridor, taste=None)

    arc_shape, arc_reason = choose_shape(sky_vec)
    peak_shift = peak_shift_for(sky_vec, arc_shape)
    arc_curve = [round(v, 3) for v in sample_curve(arc_shape, request.length, peak_shift=peak_shift)]

    raw_attributions = explain_transfer(sky_vec, raw_sonic, top_n=3)
    attributions = [
        {
            "sky_dim": sky_dim,
            "sonic_dim": sonic_dim,
            "contribution": round(contribution, 4),
            "direction": "up" if contribution >= 0 else "down",
            "note": COEFFICIENT_NOTES.get((sky_dim, sonic_dim), ""),
        }
        for sky_dim, sonic_dim, contribution in raw_attributions
    ]

    rationale = build_rationale(
        sky=sky_vec,
        sonic=sonic,
        theme=active_theme,
        corridor=corridor,
        moves=moves,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    return {
        "sky": sky_vec.as_dict(),
        "sky_summary": summarise(sky_vec),
        "sonic": sonic.as_dict(),
        "raw_sonic": raw_sonic.as_dict(),
        "bpm": round(sonic.tempo_bpm, 1),
        "arc": {
            "id": arc_shape.id,
            "name": arc_shape.name,
            "description": arc_shape.description,
            "reason": arc_reason,
            "peak_at": arc_shape.peak_at,
            "control_points": [[pos, val] for pos, val in arc_shape.control_points],
            "curve": arc_curve,
        },
        "attributions": attributions,
        "theme": {
            "id": active_theme.id,
            "name": active_theme.name,
            "tagline": active_theme.tagline,
            "voice": active_theme.voice,
        },
        "suggested_theme": {
            "id": suggested_theme.id,
            "name": suggested_theme.name,
            "tagline": suggested_theme.tagline,
            "confidence": suggested_confidence,
        },
        "corridor": {
            "id": corridor.id,
            "name": corridor.name,
            "width": corridor.width,
        },
        "rationale": {
            "headline": rationale.headline,
            "short_headline": short_headline(sky_vec, active_theme),
            "body": rationale.body,
            "sky_reading": list(rationale.sky_reading),
            "sonic_moves": list(rationale.sonic_moves),
            "confidence": rationale.confidence,
        },
        "elapsed_ms": elapsed_ms,
    }


def _forecast_trajectory(window: Any, reference: datetime) -> list[dict[str, Any]]:
    """Extract next-6h barometric trajectory points from ``window.history``."""
    history = getattr(window, "history", None) or []
    ref_utc = reference.replace(tzinfo=UTC) if reference.tzinfo is None else reference.astimezone(UTC)
    horizon_end = ref_utc + timedelta(hours=6, minutes=30)
    points: list[dict[str, Any]] = []
    for obs in history:
        if obs is None or getattr(obs, "time", None) is None:
            continue
        obs_t = obs.time.replace(tzinfo=UTC) if obs.time.tzinfo is None else obs.time.astimezone(UTC)
        if obs_t < ref_utc - timedelta(minutes=30) or obs_t > horizon_end:
            continue
        pressure = obs.pressure
        if pressure is None:
            continue
        hours_ahead = round((obs_t - ref_utc).total_seconds() / 3600.0, 2)
        points.append(
            {
                "time": obs_t.isoformat(),
                "hours_ahead": hours_ahead,
                "pressure_hpa": round(float(pressure), 2),
            }
        )
    points.sort(key=lambda item: item["hours_ahead"])
    return points


@router.get("/forecast", summary="Storm Approaching 3h/6h barometric forecast lookahead")
async def get_sky_forecast(
    lat: float = Query(_DEFAULT_LAT, ge=-90.0, le=90.0, description="Latitude, WGS84."),
    lon: float = Query(_DEFAULT_LON, ge=-180.0, le=180.0, description="Longitude, WGS84."),
    geocache_id: str | None = Query(
        None,
        description="Optional street-art geo-cache ID or 'random' to override lat/lon.",
    ),
    scenario: str | None = Query(
        None,
        description="Force a canned fixture scenario instead of live weather.",
    ),
    at: datetime | None = Query(
        None,
        description="Evaluate forecast lookahead relative to this instant instead of now.",
    ),
) -> dict[str, Any]:
    ledger = DegradationLedger()
    window, source_name, matched_gc, reference = await _resolve_window(
        lat=lat,
        lon=lon,
        geocache_id=geocache_id,
        scenario=scenario,
        at=at,
        ledger=ledger,
    )
    if window is None:
        neutral_sky = SkyVector.neutral()
        neutral_sonic = apply_transfer(neutral_sky)
        empty_lookahead = ForecastLookahead()
        return {
            "classification": empty_lookahead.classification,
            "horizon_hours": empty_lookahead.horizon_hours,
            "pressure_slope_3h": empty_lookahead.pressure_slope_3h,
            "pressure_slope_6h": empty_lookahead.pressure_slope_6h,
            "note": "No forecast data available.",
            "trajectory": [],
            "sonic_shift": {
                "current": neutral_sonic.as_dict(),
                "in_6h": neutral_sonic.as_dict(),
                "delta": dict(empty_lookahead.projected_sonic_delta),
                "bpm_current": round(neutral_sonic.tempo_bpm, 1),
                "bpm_in_6h": round(neutral_sonic.tempo_bpm, 1),
                "bpm_delta": 0.0,
            },
            "lookahead": empty_lookahead.model_dump(),
            "observed_at": None,
            "coordinates": None,
            "geocache": _geocache_dict(matched_gc) if matched_gc else None,
            "stale": False,
            "source": source_name,
            "degraded": not ledger.clean,
            "degradations": ledger.as_list(),
        }

    current_sky = extract_sky_vector(window, at=reference, ledger=ledger)
    if matched_gc and current_sky.coordinates:
        current_sky = current_sky.model_copy(
            update={"coordinates": current_sky.coordinates.model_copy(update={"label": matched_gc.label})}
        )
    lookahead = extract_forecast_lookahead(window, at=reference)
    current_sonic = apply_transfer(current_sky)
    current_dict = current_sonic.as_dict()
    in_6h_sonic = SonicVector.from_array(
        [clamp(current_dict[dim] + lookahead.projected_sonic_delta.get(dim, 0.0)) for dim in SONIC_DIMS]
    )

    ref_dt = (
        reference or current_sky.observed_at or getattr(window, "generated_at", None) or datetime.now(UTC)
    )
    trajectory = _forecast_trajectory(window, ref_dt)

    bpm_current = round(current_sonic.tempo_bpm, 1)
    bpm_in_6h = round(in_6h_sonic.tempo_bpm, 1)

    return {
        "classification": lookahead.classification,
        "horizon_hours": lookahead.horizon_hours,
        "pressure_slope_3h": lookahead.pressure_slope_3h,
        "pressure_slope_6h": lookahead.pressure_slope_6h,
        "note": lookahead.note,
        "trajectory": trajectory,
        "sonic_shift": {
            "current": current_dict,
            "in_6h": in_6h_sonic.as_dict(),
            "delta": dict(lookahead.projected_sonic_delta),
            "bpm_current": bpm_current,
            "bpm_in_6h": bpm_in_6h,
            "bpm_delta": round(bpm_in_6h - bpm_current, 1),
        },
        "lookahead": lookahead.model_dump(),
        "observed_at": current_sky.observed_at.isoformat() if current_sky.observed_at else None,
        "coordinates": current_sky.coordinates.model_dump() if current_sky.coordinates else None,
        "geocache": _geocache_dict(matched_gc) if matched_gc else None,
        "stale": current_sky.stale,
        "source": source_name,
        "degraded": not ledger.clean,
        "degradations": ledger.as_list(),
    }


@router.get("/scenarios", summary="Available fixture scenarios")
async def list_scenarios() -> dict[str, Any]:
    items = [
        {"id": spec.key, "name": spec.key, "description": spec.description, "tags": list(spec.tags)}
        for spec in SCENARIOS.values()
    ]
    return {
        "default": "front_collapse",
        "scenarios": items,
        "items": items,
    }
