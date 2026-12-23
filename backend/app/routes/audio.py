"""Backend-cached 30s audio preview & artwork metadata resolver.

Avoids client-side CSP exposure and per-browser rate limits by resolving track
preview metadata through hardcoded HTTPS search APIs (iTunes primary, Deezer
fallback) backed by a bounded thread-safe LRU+TTL cache. Never proxies or stores
audio bytes and never fabricates preview URLs when offline or unmatched.
"""

from __future__ import annotations

import base64
import logging
import threading
import time
from collections import OrderedDict
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query, Request

from ..config import Settings, get_settings
from ..http import get_client

log = logging.getLogger("barogroove.audio")

router = APIRouter(prefix="/api/audio", tags=["audio"])

_ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
_DEEZER_SEARCH_URL = "https://api.deezer.com/search"
_SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
_SPOTIFY_SEARCH_URL = "https://api.spotify.com/v1/search"
_HIT_TTL_SECONDS = 86400.0
_MISS_TTL_SECONDS = 300.0

_SPOTIFY_APP_TOKEN_LOCK = threading.RLock()
_SPOTIFY_APP_TOKEN: dict[str, Any] = {"token": None, "expires_at": 0.0}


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


async def _get_spotify_app_token(
    settings: Settings,
    client: httpx.AsyncClient,
) -> str | None:
    """Fetch and cache a Spotify Client Credentials token for public catalog search."""
    cid = str(getattr(settings, "spotify_client_id", "") or "").strip()
    csec = str(getattr(settings, "spotify_client_secret", "") or "").strip()
    if not cid or not csec:
        return None
    now = time.monotonic()
    with _SPOTIFY_APP_TOKEN_LOCK:
        tok = _SPOTIFY_APP_TOKEN.get("token")
        exp = float(_SPOTIFY_APP_TOKEN.get("expires_at") or 0.0)
        if isinstance(tok, str) and tok and now < exp - 60.0:
            return tok

    accounts_base = str(getattr(settings, "spotify_accounts_base", "https://accounts.spotify.com")).rstrip(
        "/"
    )
    creds = base64.b64encode(f"{cid}:{csec}".encode()).decode("ascii")
    try:
        resp = await client.post(
            f"{accounts_base}/api/token",
            headers={
                "Authorization": f"Basic {creds}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={"grant_type": "client_credentials"},
            timeout=httpx.Timeout(3.0, connect=1.5),
        )
        if resp.status_code != 200:
            return None
        payload = resp.json()
        access_token = str(payload.get("access_token") or "").strip()
        expires_in = float(payload.get("expires_in") or 3600)
        if not access_token:
            return None
        with _SPOTIFY_APP_TOKEN_LOCK:
            _SPOTIFY_APP_TOKEN["token"] = access_token
            _SPOTIFY_APP_TOKEN["expires_at"] = time.monotonic() + max(60.0, expires_in)
        return access_token
    except Exception as exc:
        log.debug("Spotify client credentials token fetch failed: %s", exc)
        return None


async def _lookup_spotify_track_uri(
    client: httpx.AsyncClient,
    settings: Settings,
    artist: str,
    title: str,
) -> str | None:
    """Resolve a canonical spotify:track:<id> URI via Spotify search for embeds."""
    app_token = await _get_spotify_app_token(settings, client)
    if not app_token:
        return None
    api_base = str(getattr(settings, "spotify_api_base", "https://api.spotify.com/v1")).rstrip("/")
    try:
        resp = await client.get(
            f"{api_base}/search",
            headers={"Authorization": f"Bearer {app_token}"},
            params={"q": f"{artist} {title}", "type": "track", "limit": "5"},
            timeout=httpx.Timeout(2.5, connect=1.5),
        )
        if resp.status_code != 200:
            return None
        items = (resp.json().get("tracks") or {}).get("items") or []
        target_a = _norm_part(artist)
        target_t = _norm_part(title)
        best_uri: str | None = None
        best_score = -1
        for item in items:
            if not isinstance(item, dict):
                continue
            uri = str(item.get("uri") or "").strip()
            if not uri.startswith("spotify:track:"):
                continue
            artists = item.get("artists") or []
            cand_artist = str(artists[0].get("name") if artists and isinstance(artists[0], dict) else "")
            score = _score_candidate(cand_artist, str(item.get("name") or ""), target_a, target_t)
            if score > best_score:
                best_score = score
                best_uri = uri
        return best_uri if best_score >= 4 else None
    except Exception as exc:
        log.debug("Spotify track URI lookup failed for %s - %s: %s", artist, title, exc)
        return None


@router.get("/preview", summary="Cached 30s audio preview & artwork metadata lookup")
async def get_audio_preview(
    request: Request,
    artist: str = Query(..., min_length=1, max_length=120),
    title: str = Query(..., min_length=1, max_length=120),
) -> dict[str, Any]:
    """Resolve Spotify embed URI plus 30s preview URL & artwork from iTunes or Deezer."""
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
        "spotify_uri": None,
        "spotify_embed_url": None,
        "cached": False,
    }

    settings = getattr(getattr(request.app, "state", None), "settings", None) or get_settings()
    if getattr(settings, "weather_offline", False):
        return base_miss

    resolved: dict[str, Any] | None = None
    spotify_uri: str | None = None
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
        spotify_uri = await _lookup_spotify_track_uri(client, settings, clean_artist, clean_title)
    except Exception as exc:
        log.debug("audio preview client error: %s", exc)
        resolved = None

    has_preview = bool(resolved and resolved.get("preview_url"))
    if not has_preview and not spotify_uri:
        _AUDIO_PREVIEW_CACHE.set(cache_key, base_miss, ttl=_MISS_TTL_SECONDS)
        return base_miss

    spotify_embed_url = (
        f"https://open.spotify.com/embed/track/{spotify_uri.split(':')[-1]}"
        if spotify_uri and spotify_uri.startswith("spotify:track:")
        else None
    )
    payload = {
        **base_miss,
        **(resolved or {}),
        "ok": True,
        "spotify_uri": spotify_uri,
        "spotify_embed_url": spotify_embed_url,
        "cached": False,
    }
    _AUDIO_PREVIEW_CACHE.set(cache_key, payload, ttl=_HIT_TTL_SECONDS)
    return payload
