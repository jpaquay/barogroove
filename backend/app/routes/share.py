"""Public playlist share landing page & cached Barograph Postcard unfurling.

Endpoints
---------
``GET /share/{playlist_id}``
    Lightweight, strictly HTML-escaped landing page carrying OpenGraph and
    Twitter Card meta tags (``og:title``, ``og:description``, ``og:image``,
    ``twitter:card=summary_large_image``) and a canonical link back to
    ``https://bg.netdev.be``.

``GET /share/{playlist_id}/postcard.svg``
    Cached (bounded LRU <= 128 cards, 1h TTL) 1200x630 SVG Barograph Postcard
    with ``ETag`` / ``If-None-Match`` (``304 Not Modified``) support.

Strict Tenancy
--------------
ONLY playlists explicitly marked ``public is True`` are served. Private,
unmarked, or nonexistent IDs always return an honest ``404`` without leaking
owner UID, track list, or title.
"""

from __future__ import annotations

import html
import inspect
import logging
import re
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import quote

from fastapi import APIRouter, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from ..a2ui.postcard import (
    POSTCARD_HEIGHT,
    POSTCARD_WIDTH,
    compute_postcard_etag,
    etag_matches,
    render_public_playlist_postcard,
)
from ..config import get_settings
from ..container import get_container
from ..contracts import Playlist, resolve_theme_id
from ..middleware.rate_limit import TokenBucketLimiter
from ..sonic.themes import THEMES

log = logging.getLogger("barogroove.routes.share")

router = APIRouter(prefix="/share", tags=["share"])

_CACHE_CONTROL_PUBLIC: Final[str] = "public, max-age=3600"
_CACHE_CONTROL_PRIVATE_MISS: Final[str] = "no-store"
_HTML_MEDIA_TYPE: Final[str] = "text/html; charset=utf-8"
_SVG_MEDIA_TYPE: Final[str] = "image/svg+xml; charset=utf-8"
_HTML_CSP: Final[str] = (
    "default-src 'none'; img-src 'self' https:; style-src 'unsafe-inline'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_SVG_CSP: Final[str] = "default-src 'none'; style-src 'unsafe-inline'"

# Conservative document-ID allowlist matching Firestore / UUID / slug IDs.
_PLAYLIST_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

# Per-IP token-bucket rate limiter protecting public share & SVG postcard routes.
SHARE_RATE_LIMIT_RPM: Final[int] = 60
SHARE_RATE_LIMIT_BURST: Final[int] = 30
_SHARE_RATE_LIMITER: TokenBucketLimiter = TokenBucketLimiter(
    requests_per_minute=SHARE_RATE_LIMIT_RPM,
    burst=SHARE_RATE_LIMIT_BURST,
)


def get_share_rate_limiter() -> TokenBucketLimiter:
    """Return the active per-IP token-bucket limiter for ``/share/*`` routes."""
    return _SHARE_RATE_LIMITER


def set_share_rate_limiter(limiter: TokenBucketLimiter | None) -> None:
    """Test/composition-root hook to replace the ``/share/*`` rate limiter."""
    global _SHARE_RATE_LIMITER
    _SHARE_RATE_LIMITER = limiter or TokenBucketLimiter(
        requests_per_minute=SHARE_RATE_LIMIT_RPM,
        burst=SHARE_RATE_LIMIT_BURST,
    )


def reset_share_rate_limiter() -> None:
    """Clear all per-IP buckets for ``/share/*`` routes."""
    _SHARE_RATE_LIMITER.reset()


def _client_ip(request: Request) -> str:
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        parts = [part.strip() for part in xff.split(",") if part.strip()]
        if parts:
            return parts[-1]
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    return str(host) if host else "unknown"


def _enforce_share_rate_limit(request: Request) -> JSONResponse | None:
    """Enforce per-IP token-bucket rate limiting before any playlist lookup.

    Running before ``_load_public_playlist`` guarantees that throttled requests
    never leak whether a private or nonexistent playlist ID exists.
    """
    limiter = get_share_rate_limiter()
    key = f"share:ip:{_client_ip(request)}"
    allowed, remaining, retry_after = limiter.allow(key)
    if allowed:
        return None
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={
            "error": "rate_limit_exceeded",
            "detail": "Too many requests. Please retry shortly.",
            "retry_after": retry_after,
        },
        headers={
            "Retry-After": str(retry_after),
            "Cache-Control": _CACHE_CONTROL_PRIVATE_MISS,
            "X-RateLimit-Limit": str(limiter.capacity),
            "X-RateLimit-Remaining": str(remaining),
        },
    )


def _esc(value: object) -> str:
    """Strictly HTML-escape any dynamic text for HTML nodes and attributes."""
    text = "" if value is None else str(value)
    cleaned = "".join(ch if (ord(ch) >= 32 or ch in "\t\n\r") else " " for ch in text)
    cleaned = " ".join(cleaned.split())
    return html.escape(cleaned, quote=True)


def _valid_playlist_id(playlist_id: str) -> bool:
    if not playlist_id or ".." in playlist_id:
        return False
    return bool(_PLAYLIST_ID_RE.fullmatch(playlist_id))


def _is_explicitly_public(candidate: Any, *, playlist_id: str, store: Any) -> bool:
    """Return True ONLY when the playlist is explicitly marked ``public == True``."""
    if isinstance(candidate, Mapping):
        return candidate.get("public") is True

    if getattr(candidate, "public", None) is True:
        return True

    model_extra = getattr(candidate, "model_extra", None)
    if isinstance(model_extra, Mapping) and model_extra.get("public") is True:
        return True

    for attr in ("_public_ids", "public_ids"):
        public_ids = getattr(store, attr, None)
        if isinstance(public_ids, (set, frozenset)) and playlist_id in public_ids:
            return True

    return False


def _coerce_playlist(candidate: Any, *, store: Any) -> Playlist | None:
    if isinstance(candidate, Playlist):
        return candidate
    if isinstance(candidate, Mapping):
        converter = getattr(store, "_to_playlist", None)
        if callable(converter):
            converted = converter(dict(candidate))
            if isinstance(converted, Playlist):
                return converted
        payload = {
            k: v
            for k, v in candidate.items()
            if not str(k).startswith("_") and k not in {"public", "updated_at"}
        }
        try:
            return Playlist.model_validate(payload)
        except Exception as exc:
            log.debug("public playlist validation failed: %s", exc)
            return None
    return None


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def _load_public_playlist(playlist_id: str) -> Playlist | None:
    """Resolve ``playlist_id`` ONLY if it exists and is explicitly ``public is True``."""
    if not _valid_playlist_id(playlist_id):
        return None

    almanac = get_container().almanac()

    # 1. Firestore-backed Almanac: inspect the raw document BEFORE _to_playlist strips `public`.
    repos = getattr(almanac, "_repos", None)
    forges = getattr(repos, "forges", None) if repos is not None else None
    forges_get = getattr(forges, "get", None) if forges is not None else None
    if callable(forges_get):
        try:
            row = await _maybe_await(forges_get(playlist_id))
        except Exception as exc:
            log.debug("forges.get(%s) failed: %s", playlist_id, exc)
            row = None
        if isinstance(row, Mapping):
            if row.get("public") is not True:
                return None
            return _coerce_playlist(row, store=almanac)

    # 2. Explicit get_public hook if provided by a store implementation.
    get_public = getattr(almanac, "get_public", None)
    if callable(get_public):
        try:
            candidate = await _maybe_await(get_public(playlist_id))
        except Exception as exc:
            log.debug("almanac.get_public(%s) failed: %s", playlist_id, exc)
            candidate = None
        if candidate is not None and _is_explicitly_public(candidate, playlist_id=playlist_id, store=almanac):
            return _coerce_playlist(candidate, store=almanac)
        return None

    # 3. In-memory Almanac store lookup.
    raw_store = getattr(almanac, "_playlists", None)
    if isinstance(raw_store, Mapping):
        candidate = raw_store.get(playlist_id)
        if candidate is None:
            return None
        if not _is_explicitly_public(candidate, playlist_id=playlist_id, store=almanac):
            return None
        return _coerce_playlist(candidate, store=almanac)

    # 4. Generic store.get(playlist_id) fallback.
    get_fn = getattr(almanac, "get", None)
    if callable(get_fn):
        try:
            candidate = await _maybe_await(get_fn(playlist_id))
        except Exception as exc:
            log.debug("almanac.get(%s) failed: %s", playlist_id, exc)
            candidate = None
        if candidate is not None and _is_explicitly_public(candidate, playlist_id=playlist_id, store=almanac):
            return _coerce_playlist(candidate, store=almanac)

    return None


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Shared playlist not found",
        headers={"Cache-Control": _CACHE_CONTROL_PRIVATE_MISS},
    )


def _public_base_url(request: Request) -> str:
    app_settings = getattr(getattr(getattr(request, "app", None), "state", None), "settings", None)
    settings = app_settings if app_settings is not None else get_settings()
    raw_host = str(getattr(settings, "public_host", "") or "bg.netdev.be").strip().rstrip("/")
    if not raw_host:
        raw_host = "bg.netdev.be"
    if raw_host.startswith("https://"):
        return raw_host
    if raw_host.startswith("http://"):
        return "https://" + raw_host[len("http://") :]
    return f"https://{raw_host}"


def _render_share_html(playlist: Playlist, *, base_url: str) -> str:
    """Render lightweight, strictly HTML-escaped OG/Twitter landing HTML.

    Never includes owner UID or sensitive account metadata.
    """
    encoded_id = quote(playlist.id, safe="")
    canonical_url = f"{base_url}/share/{encoded_id}"
    og_image_url = f"{base_url}/share/{encoded_id}/postcard.svg"

    canonical_theme = resolve_theme_id(playlist.theme_id) or playlist.theme_id
    theme = THEMES.get(canonical_theme)
    theme_name = theme.name if theme is not None else playlist.theme_id.replace("_", " ").title()

    raw_title = playlist.title.strip() if playlist.title else f"{theme_name} Barograph"
    og_title = f"{raw_title} — BAROGROOVE"

    headline = (
        playlist.rationale.headline.strip() if playlist.rationale and playlist.rationale.headline else ""
    )
    bpm = round(float(playlist.sonic_target.tempo_bpm))
    location = (
        playlist.coordinates.label.strip()
        if playlist.coordinates and playlist.coordinates.label
        else (
            playlist.sky.coordinates.label.strip()
            if playlist.sky.coordinates and playlist.sky.coordinates.label
            else ""
        )
    )
    meta_parts = [theme_name, f"{bpm} BPM"]
    if location:
        meta_parts.append(location)
    meta_summary = " · ".join(meta_parts)
    og_description = f"{headline} ({meta_summary})" if headline else f"Atmospheric playlist · {meta_summary}"

    esc_title = _esc(raw_title)
    esc_og_title = _esc(og_title)
    esc_description = _esc(og_description)
    esc_headline = _esc(headline or "Your sky has a soundtrack.")
    esc_meta_summary = _esc(meta_summary)
    esc_canonical = _esc(canonical_url)
    esc_og_image = _esc(og_image_url)
    esc_home = _esc(base_url)

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1" />\n'
        f"  <title>{esc_og_title}</title>\n"
        f'  <meta name="description" content="{esc_description}" />\n'
        f'  <link rel="canonical" href="{esc_canonical}" />\n'
        '  <meta property="og:type" content="music.playlist" />\n'
        '  <meta property="og:site_name" content="BAROGROOVE" />\n'
        f'  <meta property="og:title" content="{esc_og_title}" />\n'
        f'  <meta property="og:description" content="{esc_description}" />\n'
        f'  <meta property="og:image" content="{esc_og_image}" />\n'
        '  <meta property="og:image:type" content="image/svg+xml" />\n'
        f'  <meta property="og:image:width" content="{POSTCARD_WIDTH}" />\n'
        f'  <meta property="og:image:height" content="{POSTCARD_HEIGHT}" />\n'
        f'  <meta property="og:url" content="{esc_canonical}" />\n'
        '  <meta name="twitter:card" content="summary_large_image" />\n'
        f'  <meta name="twitter:title" content="{esc_og_title}" />\n'
        f'  <meta name="twitter:description" content="{esc_description}" />\n'
        f'  <meta name="twitter:image" content="{esc_og_image}" />\n'
        "  <style>\n"
        "    body { margin: 0; font-family: Inter, system-ui, -apple-system, sans-serif; "
        "background: #0b1120; color: #f8fafc; display: grid; place-items: center; min-height: 100vh; padding: 24px; }\n"
        "    main { max-width: 760px; width: 100%; background: #111827; border: 1px solid #1f2937; "
        "border-radius: 16px; padding: 24px; box-sizing: border-box; }\n"
        "    img { width: 100%; height: auto; border-radius: 12px; display: block; margin: 16px 0; }\n"
        "    h1 { font-size: 1.5rem; margin: 0 0 8px; }\n"
        "    p { color: #cbd5e1; line-height: 1.5; margin: 0 0 12px; }\n"
        "    .meta { font-size: 0.875rem; color: #94a3b8; }\n"
        "    a.cta { display: inline-block; margin-top: 8px; padding: 10px 18px; border-radius: 999px; "
        "background: #38bdf8; color: #082f49; font-weight: 700; text-decoration: none; }\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        "  <main>\n"
        f'    <p class="meta">BAROGROOVE · {esc_meta_summary}</p>\n'
        f"    <h1>{esc_title}</h1>\n"
        f"    <p>{esc_headline}</p>\n"
        f'    <img src="{esc_og_image}" alt="Barograph Postcard: {esc_title}" '
        f'width="{POSTCARD_WIDTH}" height="{POSTCARD_HEIGHT}" />\n'
        f'    <a class="cta" href="{esc_home}">Open BAROGROOVE</a>\n'
        "  </main>\n"
        "</body>\n"
        "</html>\n"
    )


@router.get(
    "/{playlist_id}",
    summary="Public playlist OpenGraph & Twitter Card landing page",
)
async def get_shared_playlist_page(
    playlist_id: str,
    request: Request,
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
) -> Response:
    """Serve lightweight, strictly HTML-escaped OG landing HTML for a public playlist."""
    throttled = _enforce_share_rate_limit(request)
    if throttled is not None:
        return throttled

    playlist = await _load_public_playlist(playlist_id)
    if playlist is None:
        raise _not_found()

    base_url = _public_base_url(request)
    body = _render_share_html(playlist, base_url=base_url)
    etag = compute_postcard_etag(body)
    headers = {
        "Cache-Control": _CACHE_CONTROL_PUBLIC,
        "ETag": etag,
        "Content-Security-Policy": _HTML_CSP,
        "X-Content-Type-Options": "nosniff",
        "Vary": "Accept-Encoding",
    }
    if etag_matches(if_none_match, etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=body, media_type=_HTML_MEDIA_TYPE, headers=headers)


@router.get(
    "/{playlist_id}/postcard.svg",
    summary="Cached 1200x630 SVG Barograph Postcard for a public playlist",
)
async def get_shared_playlist_postcard_svg(
    playlist_id: str,
    request: Request,
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
) -> Response:
    """Serve a cached, ETag-validated SVG Barograph Postcard for a public playlist."""
    throttled = _enforce_share_rate_limit(request)
    if throttled is not None:
        return throttled

    playlist = await _load_public_playlist(playlist_id)
    if playlist is None:
        raise _not_found()

    cached = render_public_playlist_postcard(playlist)
    headers = {
        "Cache-Control": _CACHE_CONTROL_PUBLIC,
        "ETag": cached.etag,
        "Content-Security-Policy": _SVG_CSP,
        "X-Content-Type-Options": "nosniff",
        "Vary": "Accept-Encoding",
    }
    if etag_matches(if_none_match, cached.etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=cached.svg, media_type=_SVG_MEDIA_TYPE, headers=headers)
