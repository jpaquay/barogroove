"""HTTP surface for the Creative Atmospheric Lab & Shareable SVG Barograph Postcards.

Endpoints
---------
``POST /api/lab/postcard.svg``
    Render a zero-dependency, XSS-escaped 1200x630 SVG Barograph Postcard from
    counterfactual SkyVector sliders (or a fixture scenario) plus optional
    theme, genre corridor, title, and headline.

``GET /api/forge/{playlist_id}/postcard.svg``
    Render a 1200x630 SVG Barograph Postcard for a forged playlist, enforcing
    owner/public access controls so private playlists never leak across tenants.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import Field

from ..a2ui.postcard import render_playlist_postcard_svg, render_postcard_svg
from ..container import get_container
from ..contracts import Playlist, resolve_theme_id
from ..identity import ANONYMOUS_USER_ID
from ..sonic.corridors import get_corridor
from ..sonic.target import build_target
from ..sonic.themes import get_theme, suggest_theme
from .pairing import current_user_id
from .sky import SkySimulateRequest, build_simulated_sky
from .surfaces import recent_playlist_for

router = APIRouter(prefix="/api", tags=["lab"])

_SVG_MEDIA_TYPE = "image/svg+xml; charset=utf-8"
_SVG_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
    "X-Content-Type-Options": "nosniff",
}


class PostcardRequest(SkySimulateRequest):
    """Input payload for ``POST /api/lab/postcard.svg``."""

    title: str | None = Field(default=None, max_length=160)
    headline: str | None = Field(default=None, max_length=280)
    pressure_series: list[float] | None = Field(
        default=None,
        max_length=48,
        description="Optional 6h pressure readings in hPa for the barograph sparkline.",
    )


def _is_public_playlist(playlist: Any) -> bool:
    if bool(getattr(playlist, "is_public", False)) or bool(getattr(playlist, "public", False)):
        return True
    owner = getattr(playlist, "user_id", None)
    return owner in (None, "", ANONYMOUS_USER_ID)


async def _find_playlist_with_access(playlist_id: str, caller_uid: str | None) -> Playlist:
    """Locate ``playlist_id`` and enforce owner/public tenancy checks."""
    # 1. Caller's own recent playlists (fast path)
    if caller_uid:
        recent = recent_playlist_for(caller_uid, playlist_id)
        if recent is not None:
            return recent

    # 2. Caller's own almanac history
    almanac = get_container().almanac()
    if caller_uid:
        try:
            for item in await almanac.history(caller_uid, limit=200):
                if getattr(item, "id", None) == playlist_id:
                    return item
        except Exception:
            pass

    # 3. Anonymous / demo public scope
    anon_recent = recent_playlist_for(ANONYMOUS_USER_ID, playlist_id)
    if anon_recent is not None:
        return anon_recent

    try:
        for item in await almanac.history(ANONYMOUS_USER_ID, limit=200):
            if getattr(item, "id", None) == playlist_id:
                return item
    except Exception:
        pass

    # 4. In-memory store lookup to distinguish public vs forbidden vs not-found
    raw_store = getattr(almanac, "_playlists", None)
    if isinstance(raw_store, dict) and playlist_id in raw_store:
        candidate = raw_store[playlist_id]
        if _is_public_playlist(candidate):
            return candidate
        if caller_uid is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required to access this playlist postcard",
                headers={"WWW-Authenticate": "Bearer"},
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to access this playlist postcard",
        )

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Playlist {playlist_id!r} not found",
    )


@router.post("/lab/postcard.svg", summary="Render a shareable 1200x630 SVG Barograph Postcard")
async def create_lab_postcard_svg(request: PostcardRequest) -> Response:
    """Generate a 1200x630 SVG Barograph Postcard from What-If Sky Lab sliders."""
    sky_vec = build_simulated_sky(request)

    suggested_theme, _ = suggest_theme(sky_vec)
    if request.theme_id:
        resolved_id = resolve_theme_id(request.theme_id) or request.theme_id
        active_theme = get_theme(resolved_id)
    else:
        active_theme = suggested_theme

    corridor = get_corridor(request.genre_id)
    sonic, _ = build_target(sky_vec, theme=active_theme, corridor=corridor, taste=None)

    svg = render_postcard_svg(
        sky=sky_vec,
        sonic=sonic,
        theme_id=active_theme.id,
        genre_id=corridor.id,
        title=request.title,
        headline=request.headline,
        location_label=request.location_label,
        pressure_series=request.pressure_series,
    )
    return Response(content=svg, media_type=_SVG_MEDIA_TYPE, headers=_SVG_HEADERS)


@router.get(
    "/forge/{playlist_id}/postcard.svg",
    summary="Render a 1200x630 SVG Barograph Postcard for a forged playlist",
)
async def get_forge_postcard_svg(
    playlist_id: str,
    user_id: str | None = Depends(current_user_id),
) -> Response:
    """Serve a shareable SVG postcard for a playlist if owned by the caller or public."""
    playlist = await _find_playlist_with_access(playlist_id, user_id)
    svg = render_playlist_postcard_svg(playlist)
    return Response(content=svg, media_type=_SVG_MEDIA_TYPE, headers=_SVG_HEADERS)
