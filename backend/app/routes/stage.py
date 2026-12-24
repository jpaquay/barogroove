"""1-shot Stage Bootstrap endpoint for the BAROGROOVE Living Instrument Studio.

``GET /api/stage/init`` collapses the multi-step cold-boot waterfall (sky
reading, 6h barometric forecast, 15 world street-art geo-caches, 8 themes,
genre corridors, and an initial playable setlist) into a single parallelized
round trip, while keeping module-level imports zero-SDK-heavy for Cloud Run
cold-start budgets.
"""

from __future__ import annotations

import asyncio
import math
import threading
import time
from collections import OrderedDict
from typing import Any

from fastapi import APIRouter, Depends, Query, Response

from ..contracts import Coordinates, ForgeRequest, clamp, resolve_theme_id
from .pairing import current_user_id

router = APIRouter(prefix="/api/stage", tags=["stage"])


class _StageLRUTTLCache:
    """Thread-safe bounded LRU+TTL cache for anonymous stage bootstrap payloads."""

    def __init__(self, maxsize: int = 64, ttl_seconds: float = 600.0) -> None:
        self._maxsize = max(1, int(maxsize))
        self._ttl_seconds = float(ttl_seconds)
        self._lock = threading.RLock()
        self._items: OrderedDict[tuple[Any, ...], tuple[float, dict[str, Any]]] = OrderedDict()

    def get(self, key: tuple[Any, ...]) -> dict[str, Any] | None:
        now = time.monotonic()
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            ts, payload = entry
            if (now - ts) >= self._ttl_seconds:
                self._items.pop(key, None)
                return None
            self._items.move_to_end(key)
            return dict(payload)

    def set(self, key: tuple[Any, ...], payload: dict[str, Any]) -> None:
        now = time.monotonic()
        with self._lock:
            self._items[key] = (now, dict(payload))
            self._items.move_to_end(key)
            while len(self._items) > self._maxsize:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


_STAGE_INIT_CACHE = _StageLRUTTLCache(maxsize=64, ttl_seconds=600.0)


@router.get("/init", summary="Single-roundtrip Stage bootstrap (sky + forecast + themes + playable set)")
async def get_stage_init(
    response: Response,
    lat: float | None = Query(default=None, ge=-90.0, le=90.0),
    lon: float | None = Query(default=None, ge=-180.0, le=180.0),
    geocache_id: str | None = Query(default=None),
    theme_id: str | None = Query(default=None),
    genre_id: str = Query(default="any"),
    scenario: str | None = Query(default=None),
    length: int = Query(default=12, ge=4, le=60),
    user_id: str | None = Depends(current_user_id),
) -> dict[str, Any]:
    """Return all Stage primitives in one call.

    Anonymous callers hit a 10-minute bounded LRU cache keyed by rounded
    coordinates + active lens; authenticated callers bypass the shared cache so
    their personal Last.fm taste profile and 9x7 nudge apply immediately.
    """
    t0 = time.perf_counter()

    from ..sky.fixtures import BRUSSELS
    from ..sky.geocaches import find_nearest_geocache, get_geocache, pick_random_geocache
    from ..sonic.themes import suggest_theme
    from .forge import DEMO_SEED, _execute_forge, _prepare_request
    from .sky import get_sky_forecast, get_sky_vector, list_geocaches
    from .themes import read_genres, read_themes

    resolved_gc = None
    if geocache_id == "random":
        resolved_gc = pick_random_geocache()
    elif geocache_id:
        resolved_gc = get_geocache(geocache_id)

    if resolved_gc is not None:
        eff_lat = resolved_gc.lat
        eff_lon = resolved_gc.lon
        eff_label: str | None = resolved_gc.label
    elif lat is not None and lon is not None:
        eff_lat = float(lat)
        eff_lon = float(lon)
        nearest = find_nearest_geocache(eff_lat, eff_lon)
        eff_label = nearest.label if nearest is not None else None
    else:
        default_gc = get_geocache("parcours_bd_brussels")
        if default_gc is not None:
            resolved_gc = default_gc
            eff_lat = default_gc.lat
            eff_lon = default_gc.lon
            eff_label = default_gc.label
        else:
            eff_lat = BRUSSELS.latitude
            eff_lon = BRUSSELS.longitude
            eff_label = BRUSSELS.label

    norm_theme = (resolve_theme_id(theme_id) or theme_id) if theme_id else None
    norm_genre = (genre_id or "any").strip().lower() or "any"
    norm_scenario = scenario.strip().lower() if scenario else None

    cache_key: tuple[Any, ...] | None = None
    if not user_id:
        cache_key = (
            round(eff_lat, 2),
            round(eff_lon, 2),
            resolved_gc.id if resolved_gc else None,
            norm_theme,
            norm_genre,
            norm_scenario,
            int(length),
        )
        cached_payload = _STAGE_INIT_CACHE.get(cache_key)
        if cached_payload is not None:
            cached_payload["cached"] = True
            cached_payload["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            response.headers["Cache-Control"] = "public, max-age=120"
            return cached_payload

    if norm_scenario:
        sky_res, forecast_res, gc_res = await asyncio.gather(
            get_sky_vector(
                lat=eff_lat,
                lon=eff_lon,
                geocache_id=resolved_gc.id if resolved_gc else None,
                scenario=norm_scenario,
                at=None,
            ),
            get_sky_forecast(
                lat=eff_lat,
                lon=eff_lon,
                geocache_id=resolved_gc.id if resolved_gc else None,
                scenario=norm_scenario,
                at=None,
            ),
            list_geocaches(random_pick=False, exclude_id=None),
        )
        trend_norm = float((sky_res.get("vector") or {}).get("pressure_trend_6h") or 0.0)
        bounded_trend = clamp(trend_norm, -0.99, 0.99)
        custom_trend = max(-12.0, min(12.0, math.atanh(bounded_trend) * 5.0))
        forge_req = await _prepare_request(
            ForgeRequest(
                coordinates=Coordinates(latitude=eff_lat, longitude=eff_lon, label=eff_label),
                theme_id=norm_theme,
                genre_id=norm_genre,
                length=length,
                sink="m3u",
                seed=DEMO_SEED if not user_id else None,
                geocache_id=resolved_gc.id if resolved_gc else None,
                custom_trend_hpa=custom_trend,
            ),
            user_id,
        )
        forge_res = await _execute_forge(forge_req)
    else:
        forge_req = await _prepare_request(
            ForgeRequest(
                coordinates=Coordinates(latitude=eff_lat, longitude=eff_lon, label=eff_label),
                theme_id=norm_theme,
                genre_id=norm_genre,
                length=length,
                sink="m3u",
                seed=DEMO_SEED if not user_id else None,
                geocache_id=resolved_gc.id if resolved_gc else None,
            ),
            user_id,
        )
        sky_res, forecast_res, forge_res, gc_res = await asyncio.gather(
            get_sky_vector(
                lat=eff_lat,
                lon=eff_lon,
                geocache_id=resolved_gc.id if resolved_gc else None,
                scenario=None,
                at=None,
            ),
            get_sky_forecast(
                lat=eff_lat,
                lon=eff_lon,
                geocache_id=resolved_gc.id if resolved_gc else None,
                scenario=None,
                at=None,
            ),
            _execute_forge(forge_req),
            list_geocaches(random_pick=False, exclude_id=None),
        )

    themes_res = read_themes()
    genres_res = read_genres()

    from ..contracts import SkyVector

    sky_vec_raw = sky_res.get("vector") or {}
    try:
        raw_temp_c = sky_res.get("temperature_c")
        sky_vec = SkyVector(
            **sky_vec_raw,
            temperature_c=float(raw_temp_c) if isinstance(raw_temp_c, (int, float)) else None,
        )
        suggested_theme, _ = suggest_theme(sky_vec)
        suggested_theme_id = suggested_theme.id
    except Exception:
        suggested_theme_id = forge_res.playlist.theme_id

    playlist_dump = forge_res.playlist.model_dump(mode="json")
    rationale_dump = forge_res.playlist.rationale.model_dump(mode="json")

    payload: dict[str, Any] = {
        "sky": sky_res,
        "forecast": forecast_res,
        "geocache": sky_res.get("geocache") or gc_res.get("selected"),
        "geocaches": gc_res.get("geocaches", []),
        "themes": themes_res.get("themes", []),
        "genres": genres_res.get("genres", []),
        "suggested_theme_id": suggested_theme_id,
        "playlist": playlist_dump,
        "rationale": rationale_dump,
        "degraded": list(forge_res.degraded),
        "signed_in": bool(user_id),
        "cached": False,
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }

    if cache_key is not None:
        _STAGE_INIT_CACHE.set(cache_key, payload)
        response.headers["Cache-Control"] = "public, max-age=120"
    else:
        response.headers["Cache-Control"] = "no-store"
    return payload
