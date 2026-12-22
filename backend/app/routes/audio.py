"""Backend-cached 30s audio preview & artwork metadata resolver.

Avoids client-side CSP exposure and per-browser rate limits by resolving track
preview metadata through hardcoded HTTPS search APIs (iTunes primary, Deezer
fallback) backed by a bounded thread-safe LRU+TTL cache. Never proxies or stores
audio bytes and never fabricates preview URLs when offline or unmatched.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query, Request

from ..config import get_settings
from ..http import get_client

log = logging.getLogger("barogroove.audio")

router = APIRouter(prefix="/api/audio", tags=["audio"])

_ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
_DEEZER_SEARCH_URL = "https://api.deezer.com/search"
_HIT_TTL_SECONDS = 86400.0
_MISS_TTL_SECONDS = 300.0


class _AudioLRUTTLCache:
    """Thread-safe bounded LRU cache with differentiated hit/miss TTLs."""

    def __init__(self, maxsize: int = 512) -> None:
        self._maxsize = max(1, int(maxsize))
        self._lock = threading.RLock()
        self._items: OrderedDict[tuple[str, str], tuple[float, float, dict[str, Any]]] = OrderedDict()

    def get(self, key: tuple[str, str]) -> dict[str, Any] | None:
        now = time.monotonic()
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            ts, ttl, payload = entry
            if (now - ts) >= ttl:
                self._items.pop(key, None)
                return None
            self._items.move_to_end(key)
            return dict(payload)

    def set(self, key: tuple[str, str], payload: dict[str, Any], *, ttl: float) -> None:
        now = time.monotonic()
        with self._lock:
            self._items[key] = (now, float(ttl), dict(payload))
            self._items.move_to_end(key)
            while len(self._items) > self._maxsize:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


_AUDIO_PREVIEW_CACHE = _AudioLRUTTLCache(maxsize=512)


def _norm_part(value: str) -> str:
    return " ".join(value.strip().lower().split())


def _score_candidate(
    cand_artist: str,
    cand_title: str,
    target_artist: str,
    target_title: str,
) -> int:
    ca = _norm_part(cand_artist)
    ct = _norm_part(cand_title)
    score = 0
    if ca == target_artist:
        score += 4
    elif target_artist in ca or ca in target_artist:
        score += 2
    if ct == target_title:
        score += 4
    elif target_title in ct or ct in target_title:
        score += 2
    return score


def _safe_https_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if trimmed.startswith("https://"):
        return trimmed
    if trimmed.startswith("http://"):
        return "https://" + trimmed[len("http://") :]
    return None


async def _lookup_itunes(
    client: httpx.AsyncClient,
    artist: str,
    title: str,
) -> dict[str, Any] | None:
    resp = await client.get(
        _ITUNES_SEARCH_URL,
        params={"term": f"{artist} {title}", "entity": "song", "limit": "3"},
        timeout=httpx.Timeout(2.5, connect=1.5),
    )
    if resp.status_code != 200:
        return None
    data = resp.json()
    results = data.get("results")
    if not isinstance(results, list):
        return None

    target_a = _norm_part(artist)
    target_t = _norm_part(title)
    best_item: dict[str, Any] | None = None
    best_score = -1
    for item in results:
        if not isinstance(item, dict):
            continue
        preview = _safe_https_url(item.get("previewUrl"))
        if not preview:
            continue
        score = _score_candidate(
            str(item.get("artistName") or ""),
            str(item.get("trackName") or ""),
            target_a,
            target_t,
        )
        if score > best_score:
            best_score = score
            best_item = item

    if best_item is None:
        return None

    artwork = _safe_https_url(best_item.get("artworkUrl100") or best_item.get("artworkUrl60"))
    if artwork and "100x100bb" in artwork:
        artwork = artwork.replace("100x100bb", "300x300bb")
    return {
        "ok": True,
        "source": "itunes",
        "preview_url": _safe_https_url(best_item.get("previewUrl")),
        "artwork_url": artwork,
        "track_view_url": _safe_https_url(best_item.get("trackViewUrl")),
        "duration_ms": int(best_item["trackTimeMillis"])
        if isinstance(best_item.get("trackTimeMillis"), (int, float))
        else None,
    }


async def _lookup_deezer(
    client: httpx.AsyncClient,
    artist: str,
    title: str,
) -> dict[str, Any] | None:
    resp = await client.get(
        _DEEZER_SEARCH_URL,
        params={"q": f"{artist} {title}", "limit": "3"},
        timeout=httpx.Timeout(2.5, connect=1.5),
    )
    if resp.status_code != 200:
        return None
    data = resp.json()
    results = data.get("data")
    if not isinstance(results, list):
        return None

    target_a = _norm_part(artist)
    target_t = _norm_part(title)
    best_item: dict[str, Any] | None = None
    best_score = -1
    for item in results:
        if not isinstance(item, dict):
            continue
        preview = _safe_https_url(item.get("preview"))
        if not preview:
            continue
        raw_art = item.get("artist")
        art_obj: dict[str, Any] = raw_art if isinstance(raw_art, dict) else {}
        score = _score_candidate(
            str(art_obj.get("name") or ""),
            str(item.get("title") or ""),
            target_a,
            target_t,
        )
        if score > best_score:
            best_score = score
            best_item = item

    if best_item is None:
        return None

    raw_album = best_item.get("album")
    album_obj: dict[str, Any] = raw_album if isinstance(raw_album, dict) else {}
    artwork = _safe_https_url(album_obj.get("cover_medium") or album_obj.get("cover"))
    dur_s = best_item.get("duration")
    return {
        "ok": True,
        "source": "deezer",
        "preview_url": _safe_https_url(best_item.get("preview")),
        "artwork_url": artwork,
        "track_view_url": _safe_https_url(best_item.get("link")),
        "duration_ms": int(dur_s) * 1000 if isinstance(dur_s, (int, float)) else None,
    }


@router.get("/preview", summary="Cached 30s audio preview & artwork metadata lookup")
async def get_audio_preview(
    request: Request,
    artist: str = Query(..., min_length=1, max_length=120),
    title: str = Query(..., min_length=1, max_length=120),
) -> dict[str, Any]:
    """Resolve a 30s preview URL + album artwork from iTunes or Deezer."""
    clean_artist = " ".join(artist.strip().split())
    clean_title = " ".join(title.strip().split())
    if not clean_artist or not clean_title:
        raise HTTPException(status_code=422, detail="artist and title must be non-empty")

    cache_key = (_norm_part(clean_artist), _norm_part(clean_title))
    cached = _AUDIO_PREVIEW_CACHE.get(cache_key)
    if cached is not None:
        cached["cached"] = True
        return cached

    base_miss: dict[str, Any] = {
        "ok": False,
        "artist": clean_artist,
        "title": clean_title,
        "source": "none",
        "preview_url": None,
        "artwork_url": None,
        "track_view_url": None,
        "duration_ms": None,
        "cached": False,
    }

    settings = getattr(getattr(request.app, "state", None), "settings", None) or get_settings()
    if getattr(settings, "weather_offline", False):
        return base_miss

    resolved: dict[str, Any] | None = None
    try:
        client = await get_client(settings)
        for fetcher in (_lookup_itunes, _lookup_deezer):
            try:
                resolved = await fetcher(client, clean_artist, clean_title)
            except Exception as exc:
                log.debug(
                    "audio preview %s failed for %s - %s: %s",
                    fetcher.__name__,
                    clean_artist,
                    clean_title,
                    exc,
                )
                resolved = None
            if resolved is not None and resolved.get("preview_url"):
                break
    except Exception as exc:
        log.debug("audio preview client error: %s", exc)
        resolved = None

    if resolved is None or not resolved.get("preview_url"):
        _AUDIO_PREVIEW_CACHE.set(cache_key, base_miss, ttl=_MISS_TTL_SECONDS)
        return base_miss

    payload = {
        **base_miss,
        **resolved,
        "cached": False,
    }
    _AUDIO_PREVIEW_CACHE.set(cache_key, payload, ttl=_HIT_TTL_SECONDS)
    return payload
