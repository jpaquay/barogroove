"""Audio Discovery (Listen / Hum / SoundHound & Google Hum Companion) -> Forge routes.

Combines Vertex AI Gemini 4 Multimodal Audio understanding (live room listening
or melody humming) with optional AudD acoustic fingerprinting and clean paste
extraction for discoveries found in SoundHound or Google Hum-to-Search, then
seeds BAROGROOVE's Forge engine with matching tempo, theme, and seed tracks.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from backend.app.config import Settings, get_settings
from backend.app.contracts import Coordinates, ForgeRequest, ForgeResult, resolve_theme_id
from backend.app.errors import BarogrooveError
from backend.app.firebase.auth import current_user_optional
from backend.app.gcp_auth import get_gcp_adc_token
from backend.app.gemini_client import (
    MAX_AUDIO_BASE64_CHARS,
    call_vertex_gemini4_json,
    sanitize_untrusted_text,
    select_advisor_route,
    validate_advisor_inputs,
)
from backend.app.identity import ANONYMOUS_USER_ID
from backend.app.routes.forge import _execute_forge, _prepare_request
from backend.app.sky.geocaches import get_geocache
from backend.app.sonic.corridors import list_corridors
from backend.app.sonic.themes import list_themes

log = logging.getLogger("barogroove.routes.discover")

router = APIRouter(prefix="/api/discover", tags=["discover"])

_AUDD_API_URL = "https://api.audd.io/"
_DISCOVER_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "recognized": {"type": "BOOLEAN"},
        "artist": {"type": "STRING"},
        "title": {"type": "STRING"},
        "confidence": {"type": "NUMBER"},
        "estimated_bpm": {"type": "NUMBER"},
        "recommended_theme_id": {"type": "STRING"},
        "recommended_genre_id": {"type": "STRING"},
        "mood_summary": {"type": "STRING"},
        "seed_tracks": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": [
        "recognized",
        "confidence",
        "recommended_theme_id",
        "recommended_genre_id",
        "mood_summary",
        "seed_tracks",
    ],
}

_URL_CLEAN_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_SPOTIFY_TRACK_RE = re.compile(r"open\.spotify\.com/(?:intl-[a-z]{2}/)?track/([A-Za-z0-9]{22})")


class DiscoverCapabilities(BaseModel):
    gemini_audio: bool
    soundhound_houndify: bool
    audd: bool
    google_hum_companion: bool = True
    notes: list[str] = Field(default_factory=list)


class DiscoverIdentifyRequest(BaseModel):
    mode: Literal["listen", "hum", "paste"] = "listen"
    audio_base64: str | None = Field(default=None, max_length=MAX_AUDIO_BASE64_CHARS + 256)
    audio_mime_type: str | None = None
    query_text: str | None = Field(default=None, max_length=600)
    geocache_id: str | None = None
    auto_forge: bool = True
    length: int = Field(default=14, ge=4, le=30)


class DiscoverIdentifyResponse(BaseModel):
    recognized: bool
    artist: str | None = None
    title: str | None = None
    confidence: float = 0.0
    match_source: str = "gemini_audio"
    estimated_bpm: float | None = None
    recommended_theme_id: str = "petrichor"
    recommended_genre_id: str = "any"
    mood_summary: str = ""
    seed_tracks: list[str] = Field(default_factory=list)
    engine_used: str = "gemini-helium"
    latency_ms: float = 0.0
    forge_result: ForgeResult | None = None


def _is_local_or_test(request: Request | None = None) -> bool:
    try:
        if request is not None:
            app_settings = getattr(getattr(getattr(request, "app", None), "state", None), "settings", None)
            if app_settings is not None:
                env = str(getattr(app_settings, "environment", "prod") or "prod").strip().lower()
                return env in ("local", "test")
        env = str(getattr(get_settings(), "environment", "prod") or "prod").strip().lower()
    except Exception:
        return False
    return env in ("local", "test")


async def _resolve_uid(request: Request, *, require_auth_in_prod: bool = False) -> str:
    user = await current_user_optional(request)
    if user and user.uid:
        return user.uid
    if require_auth_in_prod and not _is_local_or_test(request):
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return ANONYMOUS_USER_ID


def _settings_for(request: Request) -> Settings:
    s = getattr(getattr(request.app, "state", None), "settings", None)
    return s if isinstance(s, Settings) else get_settings()


def _valid_genre_id(raw: str | None) -> str:
    cleaned = str(raw or "any").strip().lower()
    known = {g.id for g in list_corridors()} | {"any"}
    return cleaned if cleaned in known else "any"


def _parse_pasted_discovery(raw_text: str) -> tuple[str | None, str | None, list[str]]:
    """Extract clean Artist/Title or seed strings from SoundHound, Google, or Spotify text."""
    text = sanitize_untrusted_text(raw_text, max_len=400)
    if not text:
        return None, None, []

    sp_match = _SPOTIFY_TRACK_RE.search(text)
    if sp_match:
        return None, None, [f"spotify:track:{sp_match.group(1)}"]

    # Strip pasted URLs while keeping surrounding Artist - Title text (e.g. SoundHound share text)
    stripped = _URL_CLEAN_RE.sub("", text).strip(" -|:\t\n")
    for prefix in ("i just discovered", "listening to", "via soundhound", "shared from soundhound"):
        if stripped.lower().startswith(prefix):
            stripped = stripped[len(prefix) :].strip(" -:|")
    if not stripped:
        stripped = text

    for sep in (" — ", " - ", " – ", " by "):
        if sep in stripped:
            left, right = stripped.split(sep, 1)
            a = left.strip()
            t = right.strip()
            if sep == " by ":
                a, t = right.strip(), left.strip()
            if a and t:
                return a, t, [f"{a} - {t}"]

    return None, stripped, [stripped]


def _call_audd_fingerprint(audio_b64: str, api_token: str) -> tuple[str, str] | None:
    """Optional AudD audio fingerprint lookup when BG_AUDD_API_TOKEN is configured."""
    if not audio_b64 or not api_token:
        return None
    try:
        resp = httpx.post(
            _AUDD_API_URL,
            data={"api_token": api_token, "audio": audio_b64, "return": "spotify"},
            timeout=httpx.Timeout(6.0, connect=2.0),
        )
        if resp.status_code != 200:
            return None
        res = (resp.json() or {}).get("result")
        if not isinstance(res, dict):
            return None
        artist = str(res.get("artist") or "").strip()
        title = str(res.get("title") or "").strip()
        if artist and title:
            return artist, title
    except Exception as exc:
        log.debug("AudD fingerprint lookup failed: %s", exc)
    return None


@router.get("/capabilities", response_model=DiscoverCapabilities)
async def discover_capabilities(request: Request) -> DiscoverCapabilities:
    """Report which audio-discovery and companion backends are active on this deployment."""
    settings = _settings_for(request)
    token: str | None = None
    if not getattr(settings, "weather_offline", False):
        token, _ = await run_in_threadpool(get_gcp_adc_token)
    has_gemini = bool(token) or getattr(settings, "environment", "prod") in ("local", "test")
    has_houndify = bool(
        str(getattr(settings, "houndify_client_id", "") or "").strip()
        and str(getattr(settings, "houndify_client_key", "") or "").strip()
    )
    has_audd = bool(str(getattr(settings, "audd_api_token", "") or "").strip())
    notes = [
        "Gemini 4 Multimodal Audio analyzes live room audio or hummed melodies to extract tempo, mood, and seed tracks.",
        "Google Hum-to-Search has no public developer REST API; open it via Companion or paste discovered Artist - Title.",
    ]
    if not has_houndify:
        notes.append(
            "SoundHound (Houndify) API keys optional (BG_HOUNDIFY_CLIENT_ID / KEY); SoundHound share paste works immediately."
        )
    return DiscoverCapabilities(
        gemini_audio=has_gemini,
        soundhound_houndify=has_houndify,
        audd=has_audd,
        google_hum_companion=True,
        notes=notes,
    )


@router.post("/identify", response_model=DiscoverIdentifyResponse)
async def discover_identify(
    request: Request,
    payload: DiscoverIdentifyRequest,
) -> DiscoverIdentifyResponse:
    """Identify song/hum vibe via Gemini Audio (or parse SoundHound/Google text) and optionally forge a setlist."""
    t0 = time.perf_counter()
    uid = await _resolve_uid(request, require_auth_in_prod=True)
    settings = _settings_for(request)

    clean_prompt, clean_audio, audio_mime = validate_advisor_inputs(
        payload.query_text,
        payload.audio_base64,
        payload.audio_mime_type,
    )
    if not clean_audio and not clean_prompt:
        raise BarogrooveError("Provide recorded audio or a song / artist / SoundHound discovery query.")

    audd_match: tuple[str, str] | None = None
    audd_key = str(getattr(settings, "audd_api_token", "") or "").strip()
    if clean_audio and audd_key and not getattr(settings, "weather_offline", False):
        audd_match = await run_in_threadpool(_call_audd_fingerprint, clean_audio, audd_key)

    parsed_artist: str | None = None
    parsed_title: str | None = None
    seed_tracks: list[str] = []
    if audd_match:
        parsed_artist, parsed_title = audd_match
        seed_tracks = [f"{parsed_artist} - {parsed_title}"]
    elif clean_prompt:
        parsed_artist, parsed_title, seed_tracks = _parse_pasted_discovery(clean_prompt)

    recognized = bool(audd_match or (parsed_artist and parsed_title))
    confidence = 0.92 if audd_match else (0.85 if recognized else 0.35)
    match_source = (
        "audd" if audd_match else ("pasted_seed" if clean_prompt and not clean_audio else "vibe_extracted")
    )
    estimated_bpm: float | None = None
    theme_id = "petrichor"
    genre_id = "any"
    mood_summary = ""
    engine_used = "deterministic-parser"

    token: str | None = None
    project_id = str(getattr(settings, "gcp_project", "") or "")
    if not getattr(settings, "weather_offline", False):
        token, det_proj = await run_in_threadpool(get_gcp_adc_token)
        if det_proj:
            project_id = det_proj

    if token and project_id:
        valid_themes = ", ".join(t.id for t in list_themes())
        valid_genres = ", ".join(["any", *(g.id for g in list_corridors())])
        sys_inst = (
            "You are BAROGROOVE Audio Discovery. Analyze the user's song recording, hummed melody, "
            "or pasted track discovery. Be 100% honest: set recognized=true ONLY if you clearly hear "
            "recognizable lyrics/melody or a named track; for raw ambient/hum clips where exact song title "
            "is uncertain, set recognized=false, estimate BPM, mood_summary, recommended_theme_id "
            f"(one of: {valid_themes}), recommended_genre_id (one of: {valid_genres}), "
            "and 3-5 close real reference 'Artist - Title' seed_tracks fitting the sonic vibe."
        )
        parts: list[dict[str, Any]] = []
        hint_bits = [f"Discovery mode: {payload.mode}."]
        if audd_match:
            hint_bits.append(f"Audio fingerprint matched: {audd_match[0]} - {audd_match[1]}.")
        if clean_prompt:
            hint_bits.append(f"User text/paste: {clean_prompt}")
        parts.append({"text": " ".join(hint_bits)})
        if clean_audio:
            parts.append({"inlineData": {"mimeType": audio_mime, "data": clean_audio}})

        route = select_advisor_route(
            clean_prompt or payload.mode, has_audio=bool(clean_audio), settings=settings
        )
        plan = await run_in_threadpool(
            lambda: call_vertex_gemini4_json(
                system_instruction=sys_inst,
                user_parts=parts,
                token=token,
                project_id=project_id,
                route=route,
                response_schema=_DISCOVER_RESPONSE_SCHEMA,
                timeout_s=22.0,
                settings=settings,
            )
        )
        if isinstance(plan, dict):
            engine_used = str(plan.get("_resolved_model") or route.primary_model)
            if not audd_match:
                recognized = bool(plan.get("recognized", recognized))
                if plan.get("artist"):
                    parsed_artist = str(plan["artist"]).strip()
                if plan.get("title"):
                    parsed_title = str(plan["title"]).strip()
                match_source = "gemini_audio" if clean_audio else "pasted_seed"
            confidence = max(0.0, min(1.0, float(plan.get("confidence") or confidence)))
            if plan.get("estimated_bpm") is not None:
                raw_bpm = float(plan["estimated_bpm"])
                if 50.0 <= raw_bpm <= 195.0:
                    estimated_bpm = round(raw_bpm, 1)
            theme_id = resolve_theme_id(str(plan.get("recommended_theme_id") or "petrichor")) or "petrichor"
            genre_id = _valid_genre_id(plan.get("recommended_genre_id"))
            mood_summary = str(plan.get("mood_summary") or "").strip()
            ai_seeds = [str(s).strip() for s in (plan.get("seed_tracks") or []) if str(s).strip()]
            combined: list[str] = []
            for s in (
                ([f"{parsed_artist} - {parsed_title}"] if parsed_artist and parsed_title else [])
                + seed_tracks
                + ai_seeds
            ):
                if s and s not in combined:
                    combined.append(s)
            seed_tracks = combined[:6]

    if not mood_summary:
        if parsed_artist and parsed_title:
            mood_summary = f"Seeded from discovered track: {parsed_artist} — {parsed_title}."
        elif clean_audio:
            mood_summary = (
                "Captured audio melody offline; Vertex Gemini Audio unavailable to analyze live tempo/title."
            )
        else:
            mood_summary = f"Seeded playlist from pasted query: {clean_prompt or 'discovery'}."

    forge_res: ForgeResult | None = None
    if payload.auto_forge:
        gc = get_geocache(payload.geocache_id) if payload.geocache_id else None
        coords = (
            Coordinates(latitude=gc.lat, longitude=gc.lon, label=gc.label)
            if gc is not None
            else Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels")
        )
        req_model = ForgeRequest(
            coordinates=coords,
            theme_id=theme_id,
            genre_id=genre_id,
            length=payload.length,
            geocache_id=gc.id if gc is not None else None,
            seed_scrobbles=seed_tracks,
            custom_target_bpm=estimated_bpm,
            sink="auto",
        )
        prepared = await _prepare_request(req_model, uid)
        forge_res = await _execute_forge(prepared)

    return DiscoverIdentifyResponse(
        recognized=recognized,
        artist=parsed_artist,
        title=parsed_title,
        confidence=round(confidence, 2),
        match_source=match_source,
        estimated_bpm=estimated_bpm,
        recommended_theme_id=theme_id,
        recommended_genre_id=genre_id,
        mood_summary=mood_summary,
        seed_tracks=seed_tracks,
        engine_used=engine_used,
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        forge_result=forge_res,
    )
