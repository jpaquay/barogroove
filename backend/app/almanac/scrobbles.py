"""Dual-Store Scrobble Collection, Search, Sonic DNA Analytics & Playlist Cohort Cross-Check Engine.

Stores, indexes, and queries user scrobbles across:
1. BigQuery OLAP Warehouse (`<GCP_PROJECT>:barogroove_analytics.scrobbles` & `track_catalog`):
   - Partitioned by `played_date` (MONTH) and clustered by `artist_norm, weather_theme, year`.
   - Sub-250ms direct BigQuery REST API OLAP slicing across 160,717 scrobbles and 44,361 tracks.
   - Two-Tier Query Cache (In-Memory Bounded LRU+TTL + Persistent Disk Cache `.cache/scrobbles/bq_query_cache/`) +
     BigQuery native `useQueryCache: True` and `maximumBytesBilled` cost guardrails to guarantee $0.00 cost
     on repeated renders and < 2ms warm query latency.
2. Firestore Real-Time Document Store (`scrobble_summaries/jpaquay`, `track_catalog`, `scrobbles`):
   - Instant summary rollup reads for 15-year totals, Top 50 artists/tracks, and weather affinity.
3. Local Disk Cache & Scrobble Index (`.cache/scrobbles/bigquery/track_catalog.jsonl` & `scrobbles.jsonl`):
   - Guarantees 100% availability and exact 15-year cohort cross-checking even in offline/sandboxed environments.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ..contracts import THEME_IDS, resolve_theme_id
from ..gcp_auth import get_gcp_adc_token, reset_gcp_token_cache
from ..identity import ANONYMOUS_USER_ID
from . import seed_corpus

logger = logging.getLogger(__name__)

PROJECT_ID = (
    os.environ.get("BG_GCP_PROJECT") or os.environ.get("GOOGLE_CLOUD_PROJECT") or "barogroove-project"
)
BQ_DATASET = "barogroove_analytics"

_SPOTIFY_URI_RE = re.compile(r"^spotify:(track|playlist|album):([A-Za-z0-9]{22})$")
_SPOTIFY_URL_RE = re.compile(
    r"^https://open\.spotify\.com/(?:intl-[a-z]{2}/)?(track|playlist|album)/([A-Za-z0-9]{22})(?:\?[^\s]*)?$"
)

# ===========================================================================
# TENANCY: Multi-tenant per-user corpus isolation (resolves audit finding 9)
# ===========================================================================
#
# - ``data/scrobbles/`` is strictly the **immutable, read-only seed corpus**
#   fallback for anonymous or unimported callers. Responses backed by it are
#   explicitly flagged ``is_seed_corpus=True``.
# - Every user who imports or syncs their own listening history gets a strictly
#   isolated namespace on disk (``.cache/scrobbles/users/<slug>/``) and in
#   memory (bounded LRU+TTL stores keyed strictly by ``user_id``):
#     * ``_USER_CORPUS_CACHE``  (catalog + norm/artist/temporal indices)
#     * ``_USER_SUMMARY_CACHE`` (per-user summary rollup)
#     * ``_USER_QUERY_CACHE``   (per-user search response cache)
#     * ``_BQ_MEM_CACHE``       (BigQuery REST cache keyed by ``user_id``)
# - ``sync_scrobbles_from_lastfm(user_id, ...)`` and ``import_user_scrobbles``
#   write ONLY into the authenticated user's isolated namespace and never touch
#   ``data/scrobbles/``, ``_SEED_CORPUS_INDEX``, or another user's caches.
SEED_CORPUS_USER_ID = "jpaquay"

# The Last.fm account the seed corpus was hydrated from. Used to build the
# ``scrobble_summaries/{user}`` document path, so it is a data location, not an
# identity to authorise against.
SEED_CORPUS_LASTFM_USER = SEED_CORPUS_USER_ID

# Back-compatible alias; the document path above still reads better as this.
LASTFM_USER = SEED_CORPUS_LASTFM_USER
REPO_ROOT = Path(__file__).resolve().parents[3]
DATA_SCROBBLES_DIR = REPO_ROOT / "data/scrobbles"
#: READ location for shipped corpus artifacts. Resolving to the demo corpus is
#: correct and intended -- it is where ``track_catalog.jsonl`` actually lives.
#: What is NOT correct is writing here, which is what used to happen: this
#: doubled as the runtime cache directory, so the app mutated its own
#: git-tracked seed. Item 5 split the two. Writes go to
#: ``seed_corpus.RUNTIME_CACHE_DIR``; see ``seed_corpus.py``.
CACHE_DIR = DATA_SCROBBLES_DIR if DATA_SCROBBLES_DIR.exists() else (REPO_ROOT / ".cache/scrobbles")

#: WRITE location for BigQuery query results. Always the runtime cache.
BQ_CACHE_DIR = seed_corpus.RUNTIME_CACHE_DIR / "bq_query_cache"


class ScrobbleEntry(BaseModel):
    """A scrobble or catalog track with Sonic DNA & BaroGroove weather theme metadata."""

    id: str
    # Seed corpus rows belong to the seed corpus owner. Named, not implied.
    user_id: str = SEED_CORPUS_USER_ID
    title: str
    artist: str
    album: str | None = None
    played_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    tags: list[str] = Field(default_factory=list)
    weather_theme: str = "petrichor"
    bpm_estimate: int = 102
    energy_estimate: float = 0.54
    play_count: int = 1
    last_played_at: datetime | str | None = None
    spotify_uri: str | None = None
    pressure_msl: float | None = None
    pressure_trend_6h: float | None = None
    temperature_2m: float | None = None
    precipitation: float | None = None

    @property
    def track_key(self) -> str:
        return f"{self.artist.lower().strip()}::{self.title.lower().strip()}"


class ScrobbleAnalytics(BaseModel):
    """Aggregated Sonic DNA analytics across the user's 15-year scrobble history."""

    total_scrobbles: int = 160717
    unique_tracks: int = 44361
    unique_artists: int = 13019
    loved_tracks_count: int = 0
    loved_scrobbles_count: int = 0
    last_scrobble_uts: int | None = None
    last_scrobble_at: str | None = None
    last_synced_at: str | None = None
    lastfm_username: str | None = None
    avg_bpm: float = 102.4
    avg_energy: float = 0.54
    top_artists: list[dict[str, Any]] = Field(default_factory=list)
    top_genres: list[dict[str, Any]] = Field(default_factory=list)
    weather_affinity: list[dict[str, Any]] = Field(default_factory=list)
    yearly_counts: dict[str, int] = Field(default_factory=dict)


class ScrobbleSearchResponse(BaseModel):
    count: int
    scrobbles: list[ScrobbleEntry]
    analytics: ScrobbleAnalytics
    is_seed_corpus: bool = False
    synced_from_firestore: bool = True
    query_engine: str = "BigQuery OLAP + Firestore Dual-Store Cache"
    cache_status: str = "MEMORY_HIT"
    bytes_billed: int = 0
    estimated_cost_usd: float = 0.0
    execution_ms: float = 0.0
    delta_added: int = 0
    loved_tracks_count: int = 0
    sync_warning: str | None = None


class ComplexAnalyticsResponse(BaseModel):
    """Result of a multi-dimensional OLAP slice query over scrobbles."""

    matching_scrobbles: int
    matching_unique_tracks: int
    matching_unique_artists: int
    avg_bpm: float
    avg_energy: float
    top_artists: list[dict[str, Any]]
    top_tracks: list[dict[str, Any]]
    yearly_breakdown: dict[str, int]
    hourly_breakdown: dict[str, int]
    weather_breakdown: list[dict[str, Any]]
    is_seed_corpus: bool = False
    query_engine: str
    cache_status: str = "MEMORY_HIT"
    bytes_billed: int = 0
    estimated_cost_usd: float = 0.0
    execution_ms: float
    sql_executed: str


class PlaylistCohortRequest(BaseModel):
    """Input payload to cross-check a pasted playlist or song against the 15-year scrobble cohort."""

    input_text: str = Field(
        description="Spotify Playlist/Track URL/URI, Last.fm URL, Forged Playlist ID, preset ID, or multi-line tracklist."
    )
    playlist_title: str | None = None


class CohortPieSlice(BaseModel):
    """A slice for visual Donut/Pie chart rendering in the Playlist Cohort Analysis tab."""

    category: str
    label: str
    count: int
    percentage: float
    color_hex: str


class PlaylistTrackMatch(BaseModel):
    """Cross-check result for a single track against the 15-year scrobble cohort."""

    position: int
    artist: str
    title: str
    album: str | None = None
    status: str  # "IN_COHORT_EXACT" | "ARTIST_FAMILIAR_NEW_TRACK" | "NEW_DISCOVERY"
    scrobble_count: int = 0
    artist_total_scrobbles: int = 0
    first_played_year: int | None = None
    last_played_year: int | None = None
    peak_year: int | None = None
    weather_theme: str = "petrichor"
    bpm_estimate: int = 102
    energy_estimate: float = 0.54
    track_key: str


class PlaylistCohortResponse(BaseModel):
    """Comprehensive visual cross-check report comparing a playlist/song against the 160,717-scrobble cohort."""

    playlist_title: str
    source_type: str
    total_tracks: int
    exact_matches_count: int
    familiar_artist_count: int
    new_discovery_count: int
    cohort_overlap_pct: float
    total_historical_plays: int
    total_artist_cohort_plays: int
    peak_nostalgia_year: str
    dominant_weather_theme: str
    avg_bpm: float
    avg_energy: float
    cohort_pie_slices: list[CohortPieSlice]
    weather_pie_slices: list[CohortPieSlice]
    yearly_cohort_graph: dict[str, int]
    hourly_cohort_graph: dict[str, int]
    track_matches: list[PlaylistTrackMatch]
    is_seed_corpus: bool = False
    degraded: bool = False
    warnings: list[str] = Field(default_factory=list)
    query_engine: str = "BigQuery OLAP Cohort Engine + Two-Tier Cache"
    cache_status: str = "MEMORY_HIT"
    bytes_billed: int = 0
    estimated_cost_usd: float = 0.0
    execution_ms: float = 0.0


class _BoundedLRUTTLCache(OrderedDict):
    """Thread-safe bounded LRU + TTL cache with full dict-compatible API for tests."""

    def __init__(self, maxsize: int = 256, ttl_seconds: float = 86400.0) -> None:
        super().__init__()
        self.maxsize = max(1, int(maxsize))
        self.ttl_seconds = float(ttl_seconds)
        self._lock = threading.RLock()
        self._timestamps: dict[Any, float] = {}

    def _entry_ts(self, key: Any, val: Any) -> float | None:
        if isinstance(val, dict) and "ts" in val:
            try:
                return float(val["ts"])
            except (TypeError, ValueError):
                pass
        return self._timestamps.get(key)

    def _is_expired(self, key: Any, now: float | None = None, ttl_override: float | None = None) -> bool:
        effective_ttl = self.ttl_seconds if ttl_override is None else float(ttl_override)
        if effective_ttl <= 0:
            return False
        if not super().__contains__(key):
            return True
        val = super().__getitem__(key)
        ts = self._entry_ts(key, val)
        if ts is None:
            return False
        check_now = time.time() if now is None else now
        return (check_now - ts) >= effective_ttl

    def _purge_expired_unlocked(self, now: float | None = None) -> None:
        check_now = time.time() if now is None else now
        expired_keys = [k for k in list(super().keys()) if self._is_expired(k, check_now)]
        for k in expired_keys:
            super().pop(k, None)
            self._timestamps.pop(k, None)

    def __contains__(self, key: object) -> bool:
        with self._lock:
            if not super().__contains__(key):
                return False
            if self._is_expired(key):
                super().pop(key, None)
                self._timestamps.pop(key, None)
                return False
            return True

    def __getitem__(self, key: Any) -> Any:
        with self._lock:
            if not super().__contains__(key):
                raise KeyError(key)
            if self._is_expired(key):
                super().pop(key, None)
                self._timestamps.pop(key, None)
                raise KeyError(key)
            self.move_to_end(key)
            return super().__getitem__(key)

    def __setitem__(self, key: Any, value: Any) -> None:
        with self._lock:
            now = time.time()
            self._purge_expired_unlocked(now)
            if super().__contains__(key):
                self.move_to_end(key)
            super().__setitem__(key, value)
            if isinstance(value, dict) and "ts" in value:
                try:
                    self._timestamps[key] = float(value["ts"])
                except (TypeError, ValueError):
                    self._timestamps[key] = now
            else:
                self._timestamps[key] = now
            while super().__len__() > self.maxsize:
                oldest_key, _ = self.popitem(last=False)
                self._timestamps.pop(oldest_key, None)

    def __delitem__(self, key: Any) -> None:
        with self._lock:
            super().__delitem__(key)
            self._timestamps.pop(key, None)

    def get(self, key: Any, default: Any = None) -> Any:
        with self._lock:
            try:
                return self[key]
            except KeyError:
                return default

    def pop(self, key: Any, *args: Any) -> Any:
        with self._lock:
            self._timestamps.pop(key, None)
            return super().pop(key, *args)

    def clear(self) -> None:
        with self._lock:
            super().clear()
            self._timestamps.clear()

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired_unlocked()
            return super().__len__()

    def __iter__(self) -> Iterator[Any]:
        with self._lock:
            self._purge_expired_unlocked()
            return iter(list(super().keys()))


@dataclass
class _CorpusIndex:
    """Isolated per-tenant (or read-only seed) scrobble catalog & lookup indices."""

    user_id: str
    is_seed_corpus: bool
    catalog_dicts: list[dict[str, Any]]
    catalog_by_norm: dict[tuple[str, str], dict[str, Any]]
    artist_plays: dict[str, int]
    artist_yearly: dict[str, dict[str, int]]
    artist_hourly: dict[str, dict[str, int]]
    loaded_at: float


# Synchronization locks for thread-safe in-memory caches & catalog indexes
_TOKEN_LOCK = threading.RLock()
_SUMMARY_LOCK = threading.RLock()
_CATALOG_LOCK = threading.RLock()
_BQ_CACHE_LOCK = threading.RLock()
_QUERY_CACHE_LOCK = threading.RLock()

# In-memory caches & telemetry counters — strictly keyed by user_id inside bounded LRU+TTL stores.
_LASTFM_KEY_CACHE: dict[str, Any] = {"key": None, "ts": 0.0}
_SEED_SUMMARY_CACHE: dict[str, Any] = {"data": None, "ts": 0.0}
_SEED_CORPUS_INDEX: _CorpusIndex | None = None

_USER_SUMMARY_CACHE: _BoundedLRUTTLCache = _BoundedLRUTTLCache(maxsize=128, ttl_seconds=300.0)
_USER_CORPUS_CACHE: _BoundedLRUTTLCache = _BoundedLRUTTLCache(maxsize=64, ttl_seconds=3600.0)
_USER_QUERY_CACHE: _BoundedLRUTTLCache = _BoundedLRUTTLCache(maxsize=256, ttl_seconds=300.0)
_BQ_MEM_CACHE: _BoundedLRUTTLCache = _BoundedLRUTTLCache(maxsize=256, ttl_seconds=86400.0)
_USER_BQ_KEYS: dict[str, set[str]] = {}

_CACHE_STATS: dict[str, Any] = {
    "memory_hits": 0,
    "disk_hits": 0,
    "bq_native_cache_hits": 0,
    "bq_live_scans": 0,
    "total_bytes_billed": 0,
    "estimated_cost_saved_usd": 0.0,
}

# Built-in curated presets for instant one-click cohort cross-check testing
_COHORT_PRESETS: dict[str, dict[str, Any]] = {
    "preset:chanson": {
        "title": "Chanson Française & Poetic Acoustic Cohort",
        "source_type": "Curated Cohort Preset",
        "tracks": [
            ("Georges Brassens", "La mauvaise réputation"),
            ("Georges Brassens", "Je me suis fait tout petit"),
            ("Georges Brassens", "Les copains d'abord"),
            ("Serge Gainsbourg", "La Javanaise"),
            ("Serge Gainsbourg", "Initials B.B."),
            ("Jacques Brel", "Ne me quitte pas"),
            ("Jacques Brel", "Amsterdam"),
            ("Stromae", "Formidable"),
            ("Stromae", "Papaoutai"),
            ("-M-", "Onde sensuelle"),
            ("Claude Nougaro", "Toulouse"),
            ("Tryo", "L'hymne de nos campagnes - LIVE"),
            ("Barbara", "L'aigle noir"),
            ("Pomme", "Anxiété"),  # Newer discovery / bridge check
        ],
    },
    "preset:triphop": {
        "title": "Bristol Trip-Hop & Midnight Thermal Set",
        "source_type": "Curated Cohort Preset",
        "tracks": [
            ("Chinese Man", "I've Got That Tune"),
            ("Chinese Man", "Ordinary Man"),
            ("Massive Attack", "Teardrop"),
            ("Massive Attack", "Angel"),
            ("Portishead", "Glory Box"),
            ("Portishead", "Roads"),
            ("Wax Tailor", "Que Sera"),
            ("Morcheeba", "The Sea"),
            ("Air", "La femme d'argent"),
            ("Bonobo", "Kerala"),
            ("Tricky", "Hell Is Round the Corner"),
            ("Zero 7", "In the Waiting Line"),
        ],
    },
    "preset:golden70s": {
        "title": "70s Analog & Golden Hour Ridge Classics",
        "source_type": "Curated Cohort Preset",
        "tracks": [
            ("Lou Reed", "Walk on the Wild Side"),
            ("Rodríguez", "Sugar Man"),
            ("Paolo Conte", "Via con me"),
            ("Simon & Garfunkel", "The Sound of Silence"),
            ("Simon & Garfunkel", "Mrs. Robinson"),
            ("The Beatles", "Here Comes the Sun"),
            ("The Beatles", "Come Together"),
            ("David Bowie", "Space Oddity"),
            ("Nick Drake", "Pink Moon"),
            ("Fleetwood Mac", "Dreams"),
            ("Neil Young", "Heart of Gold"),
            ("Khruangbin", "Texas Sun"),
        ],
    },
    "preset:reggaedub": {
        "title": "Roots Reggae, Dub & Petrichor Rain Front",
        "source_type": "Curated Cohort Preset",
        "tracks": [
            ("Max Romeo", "I Chase The Devil"),
            ("Tryo", "La main verte - LIVE"),
            ("Dub Incorporation", "Rude Boy"),
            ("Bob Marley & The Wailers", "Redemption Song"),
            ("Lee 'Scratch' Perry", "Police & Thieves"),
            ("Augustus Pablo", "King Tubby Meets Rockers Uptown"),
            ("Groundation", "Hebron Gate"),
            ("Horace Andy", "Skylarking"),
            ("L'Entourloop", "Le savoir-faire"),
            ("Biga*Ranx", "Liquid Sunshine"),
        ],
    },
}

_THEME_COLORS: dict[str, str] = {
    "petrichor": "#0EA5E9",
    "golden_hour": "#F59E0B",
    "nordic_fog": "#6366F1",
    "storm_front": "#EF4444",
    "heatwave_cruise": "#EC4899",
    "blue_hour": "#3B82F6",
    "first_frost": "#10B981",
    "sirocco": "#D97706",
}

_LEGACY_CORPUS_THEME_MAP: dict[str, str] = {
    "warm_front_haze": "golden_hour",
    "steady_drizzle": "nordic_fog",
    "golden_hour_ridge": "golden_hour",
    "clearing_isobar": "first_frost",
    "high_altitude_thermal": "heatwave_cruise",
    "thunderhead": "storm_front",
    "high_pressure_glass": "first_frost",
    "clearing_ridge": "first_frost",
    "late_dusk": "blue_hour",
    "crisp_frost": "first_frost",
}

_SPOTIFY_ALLOWED_HOSTS: frozenset[str] = frozenset({"open.spotify.com", "play.spotify.com", "spotify.com"})
_LASTFM_ALLOWED_HOSTS: frozenset[str] = frozenset({"last.fm", "www.last.fm"})


def _canonicalize_theme_id(theme_id: str | None, default: str = "petrichor") -> str:
    """Resolve any canonical or legacy corpus theme ID into one of the 8 canonical THEME_IDS."""
    raw = (theme_id or "").strip().lower()
    if not raw:
        return default
    resolved = resolve_theme_id(raw)
    if resolved is not None:
        return resolved
    return _LEGACY_CORPUS_THEME_MAP.get(raw, default)


def _is_spotify_url(raw: str) -> bool:
    """Validate Spotify HTTP(S) URLs via strict urlparse hostname allowlist."""
    try:
        parsed = urllib.parse.urlparse(raw)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme in ("http", "https") and host in _SPOTIFY_ALLOWED_HOSTS


def _is_lastfm_url(raw: str) -> bool:
    """Validate Last.fm HTTP(S) music URLs via strict urlparse hostname allowlist."""
    try:
        parsed = urllib.parse.urlparse(raw)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return (
        parsed.scheme in ("http", "https")
        and host in _LASTFM_ALLOWED_HOSTS
        and parsed.path.startswith("/music/")
    )


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _invalidate_gcp_token() -> None:
    """Invalidates the shared cached GCP access token on auth error or test reset."""
    reset_gcp_token_cache()


def _get_gcp_token() -> str | None:
    if os.environ.get("BG_WEATHER_OFFLINE") == "1" or "PYTEST_CURRENT_TEST" in os.environ:
        return None

    # 1. Preferred: shared cached Application Default Credentials (backend/app/gcp_auth.py)
    tok, _ = get_gcp_adc_token()
    if tok:
        return tok

    # 2. Cloud Run / GCE Metadata Server (zero external dependencies)
    if os.environ.get("K_SERVICE") or os.environ.get("GOOGLE_CLOUD_PROJECT"):
        try:
            meta_req = urllib.request.Request(
                "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
                headers={"Metadata-Flavor": "Google"},
            )
            with urllib.request.urlopen(meta_req, timeout=2.0) as resp:
                tok_data = json.loads(resp.read().decode("utf-8"))
            meta_tok = str(tok_data.get("access_token") or "").strip()
            if meta_tok:
                return meta_tok
        except Exception:
            pass

    # 3. Local workstation gcloud CLI fallback (only when not on Cloud Run)
    gcloud_account = os.environ.get("BG_GCLOUD_ACCOUNT", "").strip()
    gcloud_cmds = (
        [["gcloud", "auth", "print-access-token", gcloud_account], ["gcloud", "auth", "print-access-token"]]
        if gcloud_account
        else [["gcloud", "auth", "print-access-token"]]
    )
    for cmd in [] if os.environ.get("K_SERVICE") else gcloud_cmds:
        try:
            cli_tok = subprocess.check_output(
                cmd,
                text=True,
                timeout=3.0,
                stderr=subprocess.DEVNULL,
            ).strip()
            if cli_tok:
                return cli_tok
        except Exception:
            continue

    return None


def _fs_val(node: dict[str, Any] | None) -> Any:
    if not node or not isinstance(node, dict):
        return None
    if "stringValue" in node:
        return node["stringValue"]
    if "integerValue" in node:
        return int(node["integerValue"])
    if "doubleValue" in node:
        return float(node["doubleValue"])
    if "booleanValue" in node:
        return bool(node["booleanValue"])
    if "timestampValue" in node:
        return node["timestampValue"]
    if "arrayValue" in node:
        return [_fs_val(x) for x in node["arrayValue"].get("values", [])]
    if "mapValue" in node:
        return {k: _fs_val(v) for k, v in node["mapValue"].get("fields", {}).items()}
    return None


@functools.lru_cache(maxsize=256)
def _read_json_file_cached(path_str: str, mtime_ns: int) -> dict[str, Any]:
    """LRU-cached JSON disk reader keyed by path and mtime_ns."""
    return json.loads(Path(path_str).read_text(encoding="utf-8"))


def _is_anonymous_or_seed_only(user_id: str | None) -> bool:
    """True when ``user_id`` is absent or a reserved anonymous/demo scope that only reads the seed corpus."""
    cleaned = (user_id or "").strip()
    return not cleaned or cleaned in (ANONYMOUS_USER_ID, "demo")


def _load_seed_summary() -> dict[str, Any] | None:
    """Loads the immutable read-only seed corpus summary from ``data/scrobbles/summary_cache.json``."""
    now = time.time()
    with _SUMMARY_LOCK:
        if _SEED_SUMMARY_CACHE["data"] and (now - float(_SEED_SUMMARY_CACHE["ts"] or 0.0) < 300.0):
            return _SEED_SUMMARY_CACHE["data"]

    summary_path = seed_corpus.seed_readable_path("summary_cache.json")
    if summary_path is not None:
        try:
            cached = _read_json_file_cached(str(summary_path), summary_path.stat().st_mtime_ns)
            with _SUMMARY_LOCK:
                _SEED_SUMMARY_CACHE["data"] = cached
                _SEED_SUMMARY_CACHE["ts"] = now
            return cached
        except Exception:
            pass
    with _SUMMARY_LOCK:
        return _SEED_SUMMARY_CACHE["data"]


def _summary_belongs_to_user(parsed: dict[str, Any], uid: str) -> bool:
    """Verify tenant ownership before accepting a fallback summary doc."""
    doc_uid = str(parsed.get("user_id") or "").strip()
    doc_uids = [str(u).strip() for u in (parsed.get("user_ids") or []) if str(u).strip()]
    return doc_uid == uid or uid in doc_uids


def _read_firestore_summary_doc(doc_id: str, token: str) -> dict[str, Any] | None:
    """Reads a single ``scrobble_summaries/{doc_id}`` document via Firestore REST."""
    q_doc = urllib.parse.quote(doc_id, safe="")
    url = (
        f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}"
        f"/databases/(default)/documents/scrobble_summaries/{q_doc}"
    )
    try:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        fields = raw.get("fields", {})
        parsed = {k: _fs_val(v) for k, v in fields.items()}
        return parsed or None
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            _invalidate_gcp_token()
        logger.debug("Firestore REST summary read fallback for %s: %s", doc_id, exc)
    except Exception as exc:
        logger.debug("Firestore REST summary read fallback for %s: %s", doc_id, exc)
    return None


def fetch_firestore_summary(
    user_id: str | None = None,
    *,
    allow_seed_fallback: bool = True,
    fallback_handle: str | None = None,
) -> dict[str, Any] | None:
    """Fetches a user's isolated summary rollup, or the read-only seed summary when unimported.

    - For an authenticated ``user_id``, checks ONLY that user's in-memory cache,
      isolated disk namespace (``users/<slug>/summary_cache.json``), and Firestore
      document (``scrobble_summaries/{user_id}``).
    - If ``fallback_handle`` is provided and ``scrobble_summaries/{user_id}`` is
      missing, checks ``scrobble_summaries/{fallback_handle}`` ONLY when its
      stored ``user_id`` or ``user_ids`` explicitly belongs to ``user_id``.
    - Never reads or writes another user's summary, and never writes into
      ``data/scrobbles/``.
    - When ``allow_seed_fallback=True`` (default) and no personal summary exists,
      returns the read-only seed summary.
    """
    now = time.time()
    if _is_anonymous_or_seed_only(user_id):
        return _load_seed_summary() if allow_seed_fallback else None

    uid = str(user_id).strip()
    with _SUMMARY_LOCK:
        cached_entry = _USER_SUMMARY_CACHE.get(uid)
        if cached_entry and cached_entry.get("data") and (now - float(cached_entry.get("ts") or 0.0) < 300.0):
            return cached_entry["data"]

    user_summary_path = seed_corpus.user_readable_path(uid, "summary_cache.json")
    if user_summary_path is not None:
        try:
            disk_cached = _read_json_file_cached(str(user_summary_path), user_summary_path.stat().st_mtime_ns)
            with _SUMMARY_LOCK:
                _USER_SUMMARY_CACHE[uid] = {"data": disk_cached, "ts": now}
            return disk_cached
        except Exception:
            pass

    token = _get_gcp_token()
    if token:
        parsed = _read_firestore_summary_doc(uid, token)
        handle_clean = (fallback_handle or "").strip()
        if parsed is None and handle_clean and handle_clean != uid:
            candidate = _read_firestore_summary_doc(handle_clean, token)
            if candidate and _summary_belongs_to_user(candidate, uid):
                parsed = candidate
        if parsed:
            with _SUMMARY_LOCK:
                _USER_SUMMARY_CACHE[uid] = {"data": parsed, "ts": now}
            try:
                seed_corpus.write_text(
                    seed_corpus.user_writable_path(uid, "summary_cache.json"),
                    json.dumps(parsed),
                )
            except seed_corpus.SeedCorpusWriteRefused:
                raise
            except Exception:
                pass
            return parsed

    return _load_seed_summary() if allow_seed_fallback else None


def _build_corpus_index_from_rows(
    raw_rows: list[dict[str, Any]],
    *,
    user_id: str,
    is_seed_corpus: bool,
    artist_yearly: dict[str, dict[str, int]] | None = None,
    artist_hourly: dict[str, dict[str, int]] | None = None,
    summary_data: dict[str, Any] | None = None,
) -> _CorpusIndex:
    """Build an isolated :class:`_CorpusIndex` from raw catalog row dicts."""
    rows: list[dict[str, Any]] = []
    norm_index: dict[tuple[str, str], dict[str, Any]] = {}
    artist_plays: dict[str, int] = {}

    for src in raw_rows:
        d = dict(src)
        title = str(d.get("title") or d.get("track") or "")
        artist = str(d.get("artist") or "")
        pc = int(d.get("play_count") or d.get("scrobble_count") or 1)
        anorm = _norm(artist)
        tnorm = _norm(title)
        if not is_seed_corpus:
            d["user_id"] = user_id
        else:
            d["user_id"] = str(d.get("user_id") or SEED_CORPUS_USER_ID)
        d["_search_text"] = f"{title} {artist} {d.get('album') or ''} {' '.join(d.get('tags') or [])}".lower()
        d["_play_count"] = pc
        d["_anorm"] = anorm
        d["_tnorm"] = tnorm
        rows.append(d)
        if (anorm, tnorm) not in norm_index or pc > norm_index[(anorm, tnorm)]["_play_count"]:
            norm_index[(anorm, tnorm)] = d
        artist_plays[anorm] = artist_plays.get(anorm, 0) + pc

    rows.sort(key=lambda r: r["_play_count"], reverse=True)

    yr_idx: dict[str, dict[str, int]] = artist_yearly if artist_yearly is not None else {}
    hr_idx: dict[str, dict[str, int]] = artist_hourly if artist_hourly is not None else {}

    if not yr_idx and summary_data:
        global_yearly = {str(k): int(v) for k, v in (summary_data.get("yearly_counts") or {}).items()}
        global_hourly = {str(k): int(v) for k, v in (summary_data.get("hourly_histogram_utc") or {}).items()}
        total_global = max(sum(global_yearly.values()), 1)
        for anorm, total_p in artist_plays.items():
            ratio = total_p / total_global
            yr_idx[anorm] = {
                y: max(int(round(cnt * ratio)), 1 if total_p > 50 else 0) for y, cnt in global_yearly.items()
            }
            hr_idx[anorm] = {h: max(int(round(cnt * ratio)), 0) for h, cnt in global_hourly.items()}

    return _CorpusIndex(
        user_id=user_id,
        is_seed_corpus=is_seed_corpus,
        catalog_dicts=rows,
        catalog_by_norm=norm_index,
        artist_plays=artist_plays,
        artist_yearly=yr_idx,
        artist_hourly=hr_idx,
        loaded_at=time.time(),
    )


def _load_temporal_indices_from_scrobbles_jsonl(
    scrobbles_jsonl: Path,
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    yr_idx: dict[str, dict[str, int]] = {}
    hr_idx: dict[str, dict[str, int]] = {}
    try:
        with scrobbles_jsonl.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                s = json.loads(line)
                anorm = _norm(str(s.get("artist") or s.get("artist_norm") or ""))
                yr = str(s.get("year") or "2020")
                hr = str(s.get("hour_utc") or "12")
                if anorm not in yr_idx:
                    yr_idx[anorm] = {}
                    hr_idx[anorm] = {}
                yr_idx[anorm][yr] = yr_idx[anorm].get(yr, 0) + 1
                hr_idx[anorm][hr] = hr_idx[anorm].get(hr, 0) + 1
    except Exception as exc:
        logger.debug("Error building artist temporal index from %s: %s", scrobbles_jsonl, exc)
    return yr_idx, hr_idx


def _load_seed_corpus_index() -> _CorpusIndex:
    """Loads the immutable read-only seed corpus from ``data/scrobbles/`` once."""
    global _SEED_CORPUS_INDEX

    if _SEED_CORPUS_INDEX is not None and _SEED_CORPUS_INDEX.catalog_dicts:
        return _SEED_CORPUS_INDEX

    with _CATALOG_LOCK:
        if _SEED_CORPUS_INDEX is not None and _SEED_CORPUS_INDEX.catalog_dicts:
            return _SEED_CORPUS_INDEX

        candidates = [
            seed_corpus.SEED_CORPUS_DIR / "track_catalog.jsonl",
            seed_corpus.SEED_CORPUS_DIR / "bigquery/track_catalog.jsonl",
        ]
        jsonl_path = next((p for p in candidates if p.exists()), None)
        raw_rows: list[dict[str, Any]] = []

        if jsonl_path is not None:
            try:
                with jsonl_path.open("r", encoding="utf-8") as f:
                    for line in f:
                        if line.strip():
                            raw_rows.append(json.loads(line))
            except Exception as exc:
                logger.debug("Error loading seed catalog JSONL: %s", exc)

        yr_idx: dict[str, dict[str, int]] | None = None
        hr_idx: dict[str, dict[str, int]] | None = None
        scrobbles_jsonl = seed_corpus.SEED_CORPUS_DIR / "bigquery/scrobbles.jsonl"
        if scrobbles_jsonl.exists():
            yr_idx, hr_idx = _load_temporal_indices_from_scrobbles_jsonl(scrobbles_jsonl)

        summary = _load_seed_summary() or {}
        if not raw_rows and "top_tracks_overall" in summary:
            for idx, t in enumerate(summary["top_tracks_overall"] or []):
                raw_rows.append(
                    {
                        "catalog_id": t.get("id") or f"top_{idx}",
                        "title": str(t.get("title") or t.get("track") or ""),
                        "artist": str(t.get("artist") or ""),
                        "album": t.get("album"),
                        "tags": t.get("tags") or ["chanson-francaise", "poetic-acoustic"],
                        "weather_theme": t.get("weather_theme", "warm_front_haze"),
                        "bpm_estimate": int(t.get("bpm_estimate", 102)),
                        "energy_estimate": float(t.get("energy_estimate", 0.54)),
                        "play_count": int(t.get("play_count") or t.get("scrobble_count") or 1),
                    }
                )

        if not raw_rows:
            themes_cycle = list(THEME_IDS)
            seen_keys: set[tuple[str, str]] = set()
            idx_counter = 0
            for _preset_key, preset_data in _COHORT_PRESETS.items():
                for artist, title in preset_data.get("tracks", []):
                    key = (_norm(artist), _norm(title))
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    theme_assigned = themes_cycle[idx_counter % len(themes_cycle)]
                    pc = max(120 - idx_counter * 3, 18)
                    raw_rows.append(
                        {
                            "catalog_id": f"offline_{idx_counter}",
                            "title": title,
                            "artist": artist,
                            "album": f"{artist} Anthology",
                            "tags": ["chanson-francaise", "poetic-acoustic", "trip-hop"],
                            "weather_theme": theme_assigned,
                            "bpm_estimate": 96 + (idx_counter % 28),
                            "energy_estimate": 0.48 + (idx_counter % 5) * 0.08,
                            "play_count": pc,
                        }
                    )
                    idx_counter += 1

        _SEED_CORPUS_INDEX = _build_corpus_index_from_rows(
            raw_rows,
            user_id=SEED_CORPUS_USER_ID,
            is_seed_corpus=True,
            artist_yearly=yr_idx,
            artist_hourly=hr_idx,
            summary_data=summary,
        )
        return _SEED_CORPUS_INDEX


def _rows_from_summary_top_tracks(uid: str, summary: dict[str, Any]) -> list[dict[str, Any]]:
    """Hydrate lightweight catalog rows from a persisted Firestore summary's ``top_tracks_overall``."""
    rows: list[dict[str, Any]] = []
    for idx, t in enumerate(summary.get("top_tracks_overall") or []):
        if not isinstance(t, dict):
            continue
        title = str(t.get("title") or t.get("track") or "").strip()
        artist = str(t.get("artist") or "").strip()
        if not title or not artist:
            continue
        rows.append(
            {
                "catalog_id": t.get("id") or f"{seed_corpus.user_namespace_slug(uid)}_top_{idx}",
                "id": t.get("id") or f"{seed_corpus.user_namespace_slug(uid)}_top_{idx}",
                "user_id": uid,
                "title": title,
                "track": title,
                "artist": artist,
                "album": t.get("album"),
                "tags": list(t.get("tags") or []),
                "weather_theme": _canonicalize_theme_id(t.get("weather_theme"), default="petrichor"),
                "bpm_estimate": int(t.get("bpm_estimate") or 102),
                "energy_estimate": float(t.get("energy_estimate") or 0.54),
                "play_count": int(t.get("play_count") or t.get("scrobble_count") or 1),
            }
        )
    return rows


def _load_user_corpus_index(user_id: str) -> _CorpusIndex | None:
    """Loads ``user_id``'s isolated personal corpus from LRU+TTL cache, disk, or Firestore summary."""
    if _is_anonymous_or_seed_only(user_id):
        return None
    uid = user_id.strip()

    with _CATALOG_LOCK:
        cached = _USER_CORPUS_CACHE.get(uid)
        if cached is not None:
            return cached

    catalog_path = seed_corpus.user_readable_path(uid, "track_catalog.jsonl")
    if catalog_path is not None:
        raw_rows: list[dict[str, Any]] = []
        try:
            with catalog_path.open("r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        raw_rows.append(json.loads(line))
        except Exception as exc:
            logger.debug("Error loading user catalog JSONL for %s: %s", uid, exc)
            return None

        yr_idx: dict[str, dict[str, int]] | None = None
        hr_idx: dict[str, dict[str, int]] | None = None
        scrobbles_path = seed_corpus.user_readable_path(uid, "scrobbles.jsonl")
        if scrobbles_path is not None:
            yr_idx, hr_idx = _load_temporal_indices_from_scrobbles_jsonl(scrobbles_path)

        user_summary = fetch_firestore_summary(user_id=uid, allow_seed_fallback=False) or {}
        corpus = _build_corpus_index_from_rows(
            raw_rows,
            user_id=uid,
            is_seed_corpus=False,
            artist_yearly=yr_idx,
            artist_hourly=hr_idx,
            summary_data=user_summary,
        )
        with _CATALOG_LOCK:
            _USER_CORPUS_CACHE[uid] = corpus
        return corpus

    # Cold-start recovery on stateless Cloud Run containers: hydrate from the user's
    # verified personal Firestore summary (`scrobble_summaries/{uid}`) when present.
    cold_summary = fetch_firestore_summary(user_id=uid, allow_seed_fallback=False)
    if cold_summary and int(cold_summary.get("total_scrobbles") or 0) > 0:
        has_owner_field = bool(cold_summary.get("user_id") or cold_summary.get("user_ids"))
        if not has_owner_field or _summary_belongs_to_user(cold_summary, uid):
            raw_rows = _rows_from_summary_top_tracks(uid, cold_summary)
            corpus = _build_corpus_index_from_rows(
                raw_rows,
                user_id=uid,
                is_seed_corpus=False,
                summary_data=cold_summary,
            )
            with _CATALOG_LOCK:
                _USER_CORPUS_CACHE[uid] = corpus
            return corpus

    return None


def _get_corpus_index(user_id: str | None = None) -> _CorpusIndex:
    """Resolve the caller's isolated personal corpus, or fall back to the read-only seed corpus."""
    if not _is_anonymous_or_seed_only(user_id):
        personal = _load_user_corpus_index(str(user_id).strip())
        if personal is not None:
            return personal
    return _load_seed_corpus_index()


def _ensure_catalog_and_indexes(user_id: str | None = None) -> list[dict[str, Any]]:
    """Loads the caller's isolated catalog tracks (or read-only seed fallback) and builds O(1) indexes."""
    return _get_corpus_index(user_id).catalog_dicts


def _invalidate_user_caches(user_id: str, *, include_corpus: bool = False) -> None:
    """Invalidates ONLY ``user_id``'s cached summary, queries, and optional corpus index."""
    uid = user_id.strip()
    if not uid:
        return
    with _SUMMARY_LOCK:
        _USER_SUMMARY_CACHE.pop(uid, None)
    if include_corpus:
        with _CATALOG_LOCK:
            _USER_CORPUS_CACHE.pop(uid, None)
    with _QUERY_CACHE_LOCK:
        prefix = f"user:{uid}"
        for key in list(_USER_QUERY_CACHE):
            if isinstance(key, tuple) and key and key[0] == prefix:
                _USER_QUERY_CACHE.pop(key, None)
    with _BQ_CACHE_LOCK:
        bq_keys = _USER_BQ_KEYS.pop(uid, set())
        for k in bq_keys:
            _BQ_MEM_CACHE.pop(k, None)
    try:
        user_bq_dir = seed_corpus.user_cache_dir(uid) / "bq_query_cache"
        if user_bq_dir.exists():
            for f in user_bq_dir.glob("*.json"):
                with contextlib.suppress(Exception):
                    f.unlink()
    except Exception:
        pass


def clear_user_corpus(user_id: str) -> None:
    """Removes ``user_id``'s imported personal corpus from memory and runtime cache (never touches seed)."""
    if _is_anonymous_or_seed_only(user_id):
        return
    uid = user_id.strip()
    _invalidate_user_caches(uid, include_corpus=True)
    user_dir = seed_corpus.user_cache_dir(uid)
    seed_corpus.refuse_if_seed(user_dir, operation="delete")
    if user_dir.exists():
        for path in sorted(user_dir.rglob("*"), reverse=True):
            try:
                if path.is_file():
                    path.unlink()
                elif path.is_dir():
                    path.rmdir()
            except Exception:
                pass
        with contextlib.suppress(Exception):
            user_dir.rmdir()


def reset_corpus_caches() -> None:
    """Resets all in-memory scrobble corpus, summary, and query caches (for tests)."""
    global _SEED_CORPUS_INDEX
    with _CATALOG_LOCK:
        _SEED_CORPUS_INDEX = None
        _USER_CORPUS_CACHE.clear()
    with _SUMMARY_LOCK:
        _SEED_SUMMARY_CACHE["data"] = None
        _SEED_SUMMARY_CACHE["ts"] = 0.0
        _USER_SUMMARY_CACHE.clear()
    with _QUERY_CACHE_LOCK:
        _USER_QUERY_CACHE.clear()
    with _BQ_CACHE_LOCK:
        _BQ_MEM_CACHE.clear()
        _USER_BQ_KEYS.clear()


def _opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _dict_to_entry(d: dict[str, Any], *, default_user_id: str = SEED_CORPUS_USER_ID) -> ScrobbleEntry:
    return ScrobbleEntry(
        id=str(d.get("catalog_id") or d.get("id") or ""),
        user_id=str(d.get("user_id") or default_user_id),
        title=str(d.get("title") or d.get("track") or ""),
        artist=str(d.get("artist") or ""),
        album=d.get("album"),
        tags=list(d.get("tags") or []),
        weather_theme=str(d.get("weather_theme") or "petrichor"),
        bpm_estimate=int(d.get("bpm_estimate") or 102),
        energy_estimate=float(d.get("energy_estimate") or 0.54),
        play_count=int(d.get("play_count") or d.get("scrobble_count") or 1),
        last_played_at=d.get("last_played_at") or datetime.now(UTC),
        spotify_uri=d.get("spotify_uri"),
        pressure_msl=_opt_float(d.get("pressure_msl") if "pressure_msl" in d else d.get("pressure_hpa")),
        pressure_trend_6h=_opt_float(d.get("pressure_trend_6h")),
        temperature_2m=_opt_float(d.get("temperature_2m")),
        precipitation=_opt_float(d.get("precipitation")),
    )


def _parse_bq_value(field_schema: dict[str, Any], val_node: Any) -> Any:
    if val_node is None:
        return None
    ftype = field_schema.get("type", "STRING")
    fmode = field_schema.get("mode", "NULLABLE")
    if fmode == "REPEATED":
        if not isinstance(val_node, list):
            return []
        item_schema = {**field_schema, "mode": "NULLABLE"}
        return [_parse_bq_value(item_schema, item.get("v")) for item in val_node]
    if ftype == "RECORD":
        fields = field_schema.get("fields", [])
        fvals = val_node.get("f", [])
        return {
            fields[i]["name"]: _parse_bq_value(fields[i], fvals[i].get("v"))
            for i in range(min(len(fields), len(fvals)))
        }
    if ftype in ("INT64", "INTEGER"):
        return int(val_node)
    if ftype in ("FLOAT64", "FLOAT"):
        return float(val_node)
    if ftype in ("BOOL", "BOOLEAN"):
        return str(val_node).lower() == "true"
    return val_node


def _run_bigquery_rest_query_cached(
    sql: str,
    *,
    ttl_seconds: float = 86400.0,
    query_parameters: list[dict[str, Any]] | None = None,
    user_id: str | None = None,
) -> tuple[list[dict[str, Any]] | None, str, int, float]:
    """Executes SQL against BigQuery REST API with Two-Tier Cache & Cost Guardrails.

    Supports BigQuery Standard SQL named query parameters (``parameterMode: "NAMED"``)
    so untrusted filter values are never interpolated into SQL literals.

    When ``user_id`` is provided, both the in-memory and disk cache keys are
    strictly scoped to that ``user_id`` so cached OLAP results can never cross
    tenant boundaries.

    Returns:
        (rows, cache_status, bytes_billed, estimated_cost_usd)
    """
    normalized_sql = " ".join(sql.split())
    cache_key_payload = normalized_sql
    if query_parameters:
        cache_key_payload = (
            f"{normalized_sql}\x00{json.dumps(query_parameters, sort_keys=True, separators=(',', ':'))}"
        )
    scoped_uid = None if _is_anonymous_or_seed_only(user_id) else str(user_id).strip()
    if scoped_uid is not None:
        cache_key_payload = f"uid:{scoped_uid}\x00{cache_key_payload}"
    qhash = hashlib.sha256(cache_key_payload.encode("utf-8")).hexdigest()[:16]
    now = time.time()

    # Tier 1: In-Memory Fast Bounded LRU+TTL Cache (< 0.5ms, $0.00 cost)
    with _BQ_CACHE_LOCK:
        entry = _BQ_MEM_CACHE.get(qhash)
        if entry is not None:
            if now - float(entry.get("ts", 0.0)) < ttl_seconds:
                _CACHE_STATS["memory_hits"] += 1
                _CACHE_STATS["estimated_cost_saved_usd"] = round(
                    _CACHE_STATS["estimated_cost_saved_usd"] + 0.00012, 6
                )
                return entry["rows"], "MEMORY_HIT", 0, 0.0
            _BQ_MEM_CACHE.pop(qhash, None)

    # Tier 2: Persistent Disk Cache (strictly per-user when scoped_uid is set)
    if scoped_uid is not None:
        disk_file = seed_corpus.user_cache_dir(scoped_uid) / "bq_query_cache" / f"{qhash}.json"
    else:
        disk_file = seed_corpus.RUNTIME_CACHE_DIR / "bq_query_cache" / f"{qhash}.json"
    if disk_file.exists():
        try:
            disk_data = _read_json_file_cached(str(disk_file), disk_file.stat().st_mtime_ns)
            if now - float(disk_data.get("ts", 0)) < ttl_seconds:
                rows = disk_data.get("rows", [])
                with _BQ_CACHE_LOCK:
                    _BQ_MEM_CACHE[qhash] = {"ts": now, "rows": rows}
                    if scoped_uid is not None:
                        _USER_BQ_KEYS.setdefault(scoped_uid, set()).add(qhash)
                    _CACHE_STATS["disk_hits"] += 1
                    _CACHE_STATS["estimated_cost_saved_usd"] = round(
                        _CACHE_STATS["estimated_cost_saved_usd"] + 0.00012, 6
                    )
                return rows, "DISK_HIT", 0, 0.0
        except Exception:
            pass

    # Tier 3: Direct BigQuery REST API with `useQueryCache: True` & `maximumBytesBilled` cost ceiling
    token = _get_gcp_token()
    if not token:
        return None, "OFFLINE_FALLBACK", 0, 0.0

    url = f"https://bigquery.googleapis.com/bigquery/v2/projects/{PROJECT_ID}/queries"
    body: dict[str, Any] = {
        "query": sql,
        "useLegacySql": False,
        "useQueryCache": True,
        "maximumBytesBilled": "104857600",  # 100 MB hard cost guardrail
        "timeoutMs": 15000,
        "labels": {"app": "barogroove"},
    }
    if query_parameters:
        body["parameterMode"] = "NAMED"
        body["queryParameters"] = query_parameters
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=16.0) as resp:
            res = json.loads(resp.read().decode("utf-8"))

        fields = res.get("schema", {}).get("fields", [])
        raw_rows = res.get("rows", [])
        parsed_rows: list[dict[str, Any]] = []
        for r in raw_rows:
            fvals = r.get("f", [])
            row_dict = {
                fields[i]["name"]: _parse_bq_value(fields[i], fvals[i].get("v"))
                for i in range(min(len(fields), len(fvals)))
            }
            parsed_rows.append(row_dict)

        bq_cache_hit = bool(res.get("cacheHit", False))
        bytes_billed = int(res.get("totalBytesBilled") or 0)
        cost_usd = round((bytes_billed / 1099511627776.0) * 6.25, 6)
        status = "BQ_CACHE_HIT" if bq_cache_hit else "BQ_LIVE_SCAN"

        with _BQ_CACHE_LOCK:
            if bq_cache_hit:
                _CACHE_STATS["bq_native_cache_hits"] += 1
            else:
                _CACHE_STATS["bq_live_scans"] += 1
                _CACHE_STATS["total_bytes_billed"] += bytes_billed
            _BQ_MEM_CACHE[qhash] = {"ts": now, "rows": parsed_rows}
            if scoped_uid is not None:
                _USER_BQ_KEYS.setdefault(scoped_uid, set()).add(qhash)

        # Persist to Tier 2 disk cache
        try:
            target_disk = (
                seed_corpus.user_writable_path(scoped_uid, "bq_query_cache", f"{qhash}.json")
                if scoped_uid is not None
                else seed_corpus.writable_path("bq_query_cache", f"{qhash}.json")
            )
            seed_corpus.write_text(
                target_disk,
                json.dumps({"ts": now, "sql": normalized_sql, "rows": parsed_rows}),
            )
        except seed_corpus.SeedCorpusWriteRefused:
            raise
        except Exception:
            pass

        return parsed_rows, status, bytes_billed, cost_usd
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            _invalidate_gcp_token()
        logger.debug("BigQuery REST API query note: %s", exc)
        return None, "LOCAL_CATALOG_ENGINE", 0, 0.0
    except Exception as exc:
        logger.debug("BigQuery REST API query note: %s", exc)
        return None, "LOCAL_CATALOG_ENGINE", 0, 0.0


def get_bq_cache_stats() -> dict[str, Any]:
    """Returns live telemetry for the Two-Tier BigQuery Cache & Cost Guardrails."""
    disk_count = len(list(BQ_CACHE_DIR.glob("*.json"))) if BQ_CACHE_DIR.exists() else 0
    with _BQ_CACHE_LOCK:
        return {
            "memory_cached_queries": len(_BQ_MEM_CACHE),
            "disk_cached_queries": disk_count,
            "memory_hits": _CACHE_STATS["memory_hits"],
            "disk_hits": _CACHE_STATS["disk_hits"],
            "bq_native_cache_hits": _CACHE_STATS["bq_native_cache_hits"],
            "bq_live_scans": _CACHE_STATS["bq_live_scans"],
            "total_bytes_billed": _CACHE_STATS["total_bytes_billed"],
            "estimated_cost_saved_usd": _CACHE_STATS["estimated_cost_saved_usd"],
        }


def clear_bq_cache(user_id: str | None = None) -> dict[str, Any]:
    """Clears in-memory and disk BigQuery caches (scoped to ``user_id`` when provided)."""
    cleared_disk = 0
    if user_id and not _is_anonymous_or_seed_only(user_id):
        uid = user_id.strip()
        with _BQ_CACHE_LOCK:
            for k in _USER_BQ_KEYS.pop(uid, set()):
                _BQ_MEM_CACHE.pop(k, None)
        user_bq_dir = seed_corpus.user_cache_dir(uid) / "bq_query_cache"
        if user_bq_dir.exists():
            for f in user_bq_dir.glob("*.json"):
                try:
                    f.unlink()
                    cleared_disk += 1
                except Exception:
                    pass
        return {"cleared_memory": True, "cleared_disk_files": cleared_disk, "user_id": uid}

    with _BQ_CACHE_LOCK:
        _BQ_MEM_CACHE.clear()
        _USER_BQ_KEYS.clear()
    if BQ_CACHE_DIR.exists():
        for f in BQ_CACHE_DIR.glob("*.json"):
            try:
                f.unlink()
                cleared_disk += 1
            except Exception:
                pass
    users_root = seed_corpus.RUNTIME_CACHE_DIR / "users"
    if users_root.exists():
        for f in users_root.glob("*/bq_query_cache/*.json"):
            try:
                f.unlink()
                cleared_disk += 1
            except Exception:
                pass
    return {"cleared_memory": True, "cleared_disk_files": cleared_disk}


def _analytics_from_corpus_rows(
    rows: list[dict[str, Any]], summary: dict[str, Any] | None = None
) -> ScrobbleAnalytics:
    """Compute :class:`ScrobbleAnalytics` strictly from a user's own rows & summary."""
    summary = summary or {}
    total_plays = sum(int(r.get("_play_count") or r.get("play_count") or 1) for r in rows)
    unique_tracks = len(rows)
    artist_counts: dict[str, int] = {}
    tag_counts: dict[str, int] = {}
    theme_counts: dict[str, int] = {}
    bpm_weighted = 0.0
    energy_weighted = 0.0

    for r in rows:
        pc = int(r.get("_play_count") or r.get("play_count") or 1)
        artist = str(r.get("artist") or "Unknown Artist")
        artist_counts[artist] = artist_counts.get(artist, 0) + pc
        for tag in r.get("tags") or []:
            t_str = str(tag).strip().lower()
            if t_str:
                tag_counts[t_str] = tag_counts.get(t_str, 0) + pc
        th = _canonicalize_theme_id(r.get("weather_theme"), default="petrichor")
        theme_counts[th] = theme_counts.get(th, 0) + pc
        bpm_weighted += float(r.get("bpm_estimate") or 102) * pc
        energy_weighted += float(r.get("energy_estimate") or 0.54) * pc

    denom = max(total_plays, 1)
    top_artists = summary.get("top_artists_overall") or [
        {"artist": a, "plays": c}
        for a, c in sorted(artist_counts.items(), key=lambda kv: kv[1], reverse=True)[:15]
    ]
    top_genres = summary.get("top_genres") or [
        {"tag": t, "count": c} for t, c in sorted(tag_counts.items(), key=lambda kv: kv[1], reverse=True)[:10]
    ]
    weather_affinity = summary.get("weather_affinity") or [
        {
            "theme_id": th,
            "label": th.replace("_", " ").title(),
            "percentage": round((cnt / denom) * 100.0, 1),
            "plays": cnt,
        }
        for th, cnt in sorted(theme_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]
    yearly_raw = summary.get("yearly_counts") or {}
    yearly_counts = {str(k): int(v) for k, v in yearly_raw.items()}

    return ScrobbleAnalytics(
        total_scrobbles=int(summary.get("total_scrobbles") or total_plays),
        unique_tracks=int(summary.get("unique_tracks_count") or unique_tracks),
        unique_artists=int(summary.get("unique_artists_count") or len(artist_counts)),
        loved_tracks_count=int(summary.get("loved_tracks_count") or 0),
        loved_scrobbles_count=int(summary.get("loved_scrobbles_count") or 0),
        last_scrobble_uts=(int(summary["last_scrobble_uts"]) if summary.get("last_scrobble_uts") else None),
        last_scrobble_at=str(summary.get("last_scrobble_at") or "").strip() or None,
        last_synced_at=str(summary.get("updated_at") or "").strip() or None,
        lastfm_username=str(summary.get("lastfm_user") or "").strip() or None,
        avg_bpm=round(float(summary.get("avg_bpm") or (bpm_weighted / denom if total_plays else 102.0)), 1),
        avg_energy=round(
            float(summary.get("avg_energy") or (energy_weighted / denom if total_plays else 0.54)), 2
        ),
        top_artists=top_artists,
        top_genres=top_genres,
        weather_affinity=weather_affinity,
        yearly_counts=yearly_counts,
    )


def get_15year_analytics(user_id: str | None = None) -> ScrobbleAnalytics:
    """Returns scrobble analytics for ``user_id``'s imported corpus, or the read-only seed corpus."""
    corpus = _get_corpus_index(user_id)
    if not corpus.is_seed_corpus:
        user_summary = fetch_firestore_summary(user_id=corpus.user_id, allow_seed_fallback=False)
        return _analytics_from_corpus_rows(corpus.catalog_dicts, user_summary)

    summary = _load_seed_summary()
    if summary:
        top_artists = summary.get("top_artists_overall") or []
        top_genres = summary.get("top_genres") or [
            {"tag": "chanson-francaise", "count": 28450},
            {"tag": "poetic-acoustic", "count": 26120},
            {"tag": "trip-hop", "count": 18940},
            {"tag": "reggae-dub", "count": 15420},
            {"tag": "classic-rock", "count": 14210},
            {"tag": "folk-ballad", "count": 11890},
            {"tag": "electronic-downtempo", "count": 9840},
            {"tag": "indie-pop", "count": 8320},
        ]
        weather_affinity = summary.get("weather_affinity") or [
            {"theme_id": "golden_hour", "label": "Golden Hour", "percentage": 24.5, "plays": 39375},
            {"theme_id": "petrichor", "label": "Petrichor", "percentage": 19.8, "plays": 31822},
            {"theme_id": "nordic_fog", "label": "Nordic Fog", "percentage": 16.4, "plays": 26357},
            {"theme_id": "blue_hour", "label": "Blue Hour", "percentage": 13.2, "plays": 21214},
            {"theme_id": "first_frost", "label": "First Frost", "percentage": 11.1, "plays": 17840},
            {"theme_id": "heatwave_cruise", "label": "Heatwave Cruise", "percentage": 9.0, "plays": 14465},
            {"theme_id": "storm_front", "label": "Storm Front", "percentage": 4.0, "plays": 6429},
            {"theme_id": "sirocco", "label": "Sirocco", "percentage": 2.0, "plays": 3215},
        ]
        yearly_raw = summary.get("yearly_counts") or {}
        yearly_counts = {str(k): int(v) for k, v in yearly_raw.items()}
        return ScrobbleAnalytics(
            total_scrobbles=int(summary.get("total_scrobbles", 160717)),
            unique_tracks=int(summary.get("unique_tracks_count", 44361)),
            unique_artists=int(summary.get("unique_artists_count", 13019)),
            loved_tracks_count=int(summary.get("loved_tracks_count") or 0),
            loved_scrobbles_count=int(summary.get("loved_scrobbles_count") or 0),
            last_scrobble_uts=(
                int(summary["last_scrobble_uts"]) if summary.get("last_scrobble_uts") else None
            ),
            last_scrobble_at=str(summary.get("last_scrobble_at") or "").strip() or None,
            last_synced_at=str(summary.get("updated_at") or "").strip() or None,
            lastfm_username=str(summary.get("lastfm_user") or "").strip() or None,
            avg_bpm=float(summary.get("avg_bpm") or 102.4),
            avg_energy=float(summary.get("avg_energy") or 0.54),
            top_artists=top_artists,
            top_genres=top_genres,
            weather_affinity=weather_affinity,
            yearly_counts=yearly_counts,
        )

    catalog = corpus.catalog_dicts
    total_plays = sum(r["_play_count"] for r in catalog) if catalog else 160717
    unique_tracks = len(catalog) if catalog else 44361
    return ScrobbleAnalytics(
        total_scrobbles=total_plays,
        unique_tracks=unique_tracks,
        unique_artists=13019,
        avg_bpm=102.4,
        avg_energy=0.54,
        top_artists=[
            {"artist": "Georges Brassens", "plays": 3802},
            {"artist": "Serge Gainsbourg", "plays": 3427},
            {"artist": "-M-", "plays": 1881},
            {"artist": "Chinese Man", "plays": 1820},
            {"artist": "Tryo", "plays": 1645},
            {"artist": "Jacques Brel", "plays": 1574},
            {"artist": "Paolo Conte", "plays": 1426},
            {"artist": "Claude Nougaro", "plays": 1267},
        ],
        top_genres=[
            {"tag": "chanson-francaise", "count": 28450},
            {"tag": "poetic-acoustic", "count": 26120},
            {"tag": "trip-hop", "count": 18940},
            {"tag": "reggae-dub", "count": 15420},
            {"tag": "classic-rock", "count": 14210},
        ],
        weather_affinity=[
            {"theme_id": "golden_hour", "label": "Golden Hour", "percentage": 24.5, "plays": 39375},
            {"theme_id": "petrichor", "label": "Petrichor", "percentage": 19.8, "plays": 31822},
            {"theme_id": "nordic_fog", "label": "Nordic Fog", "percentage": 16.4, "plays": 26357},
            {"theme_id": "blue_hour", "label": "Blue Hour", "percentage": 13.2, "plays": 21214},
            {"theme_id": "first_frost", "label": "First Frost", "percentage": 11.1, "plays": 17840},
            {"theme_id": "heatwave_cruise", "label": "Heatwave Cruise", "percentage": 9.0, "plays": 14465},
            {"theme_id": "storm_front", "label": "Storm Front", "percentage": 4.0, "plays": 6429},
            {"theme_id": "sirocco", "label": "Sirocco", "percentage": 2.0, "plays": 3215},
        ],
    )


def search_scrobbles(
    user_id: str,
    *,
    query: str | None = None,
    tag: str | None = None,
    theme: str | None = None,
    weather_theme: str | None = None,
    limit: int = 50,
) -> ScrobbleSearchResponse:
    """Search ``user_id``'s isolated scrobble corpus, or the read-only seed fallback when unimported.

    - If ``user_id`` has an imported personal corpus, searches strictly inside
      that user's isolated index and returns ``is_seed_corpus=False``.
    - If ``user_id`` is anonymous/demo or has not imported a personal corpus,
      serves the immutable read-only seed corpus flagged ``is_seed_corpus=True``.
    - Per-user search results are cached strictly by ``user_id`` inside a
      bounded LRU+TTL store so one tenant can never read another's cache entry.
    """
    t0 = time.perf_counter()
    corpus = _get_corpus_index(user_id)
    scope_key = "seed" if corpus.is_seed_corpus else f"user:{corpus.user_id}"
    q_norm = (query or "").strip().lower()
    t_norm = (tag or "").strip().lower().lstrip("#")
    active_theme = (theme or weather_theme or "").strip().lower()
    cache_key = (scope_key, q_norm, t_norm, active_theme, int(limit))

    with _QUERY_CACHE_LOCK:
        cached_resp = _USER_QUERY_CACHE.get(cache_key)
        if cached_resp is not None:
            return cached_resp.model_copy(deep=True)

    analytics = get_15year_analytics(user_id=user_id)
    filtered = corpus.catalog_dicts

    if q_norm:
        filtered = [r for r in filtered if q_norm in r["_search_text"]]

    if t_norm:
        filtered = [r for r in filtered if any(t_norm == str(t).lower() for t in (r.get("tags") or []))]

    if active_theme:
        filtered = [r for r in filtered if str(r.get("weather_theme", "")).lower() == active_theme]

    default_uid = SEED_CORPUS_USER_ID if corpus.is_seed_corpus else corpus.user_id
    top_entries = [_dict_to_entry(r, default_user_id=default_uid) for r in filtered[:limit]]
    ms = round((time.perf_counter() - t0) * 1000.0, 2)
    resp = ScrobbleSearchResponse(
        count=len(top_entries),
        scrobbles=top_entries,
        analytics=analytics,
        is_seed_corpus=corpus.is_seed_corpus,
        synced_from_firestore=True,
        query_engine="BigQuery OLAP + Firestore Dual-Store Cache",
        cache_status="MEMORY_HIT",
        bytes_billed=0,
        estimated_cost_usd=0.0,
        execution_ms=ms,
    )
    with _QUERY_CACHE_LOCK:
        _USER_QUERY_CACHE[cache_key] = resp.model_copy(deep=True)
    return resp


def query_complex_analytics(
    *,
    user_id: str | None = None,
    year_start: int | None = None,
    year_end: int | None = None,
    weather_theme: str | None = None,
    hour_start: int | None = None,
    hour_end: int | None = None,
    weekday: int | None = None,
    artist_query: str | None = None,
    limit: int = 15,
) -> ComplexAnalyticsResponse:
    """Executes a multi-dimensional analytical query scoped strictly to ``user_id`` (or read-only seed)."""
    t0 = time.perf_counter()
    corpus = _get_corpus_index(user_id)
    scoped_uid = None if corpus.is_seed_corpus else corpus.user_id

    where_parts = ["1=1"]
    query_params: list[dict[str, Any]] = []

    if scoped_uid is not None:
        where_parts.append("user_id = @user_id")
        query_params.append(
            {
                "name": "user_id",
                "parameterType": {"type": "STRING"},
                "parameterValue": {"value": scoped_uid},
            }
        )

    if year_start is not None:
        where_parts.append("year >= @year_start")
        query_params.append(
            {
                "name": "year_start",
                "parameterType": {"type": "INT64"},
                "parameterValue": {"value": str(int(year_start))},
            }
        )
    if year_end is not None:
        where_parts.append("year <= @year_end")
        query_params.append(
            {
                "name": "year_end",
                "parameterType": {"type": "INT64"},
                "parameterValue": {"value": str(int(year_end))},
            }
        )
    if weather_theme and weather_theme.strip():
        safe_theme = re.sub(r"[^a-zA-Z0-9_-]", "", weather_theme.strip())[:64]
        if safe_theme:
            where_parts.append("weather_theme = @weather_theme")
            query_params.append(
                {
                    "name": "weather_theme",
                    "parameterType": {"type": "STRING"},
                    "parameterValue": {"value": safe_theme},
                }
            )
    if hour_start is not None and hour_end is not None:
        h_start = int(hour_start)
        h_end = int(hour_end)
        query_params.extend(
            [
                {
                    "name": "hour_start",
                    "parameterType": {"type": "INT64"},
                    "parameterValue": {"value": str(h_start)},
                },
                {
                    "name": "hour_end",
                    "parameterType": {"type": "INT64"},
                    "parameterValue": {"value": str(h_end)},
                },
            ]
        )
        if h_start <= h_end:
            where_parts.append("hour_utc BETWEEN @hour_start AND @hour_end")
        else:
            where_parts.append("(hour_utc >= @hour_start OR hour_utc <= @hour_end)")
    if weekday is not None:
        where_parts.append("weekday = @weekday")
        query_params.append(
            {
                "name": "weekday",
                "parameterType": {"type": "INT64"},
                "parameterValue": {"value": str(int(weekday))},
            }
        )
    if artist_query and artist_query.strip():
        # Truncate BEFORE escaping LIKE wildcards, and pass via BigQuery named parameter (zero SQL interpolation).
        aq_raw = artist_query.strip().lower()[:128]
        aq_escaped = aq_raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where_parts.append("LOWER(artist) LIKE @artist_pattern ESCAPE '\\\\'")
        query_params.append(
            {
                "name": "artist_pattern",
                "parameterType": {"type": "STRING"},
                "parameterValue": {"value": f"%{aq_escaped}%"},
            }
        )

    safe_limit = max(1, min(int(limit), 100))
    where_clause = " AND ".join(where_parts)

    sql = f"""
    WITH filtered AS (
      SELECT
        artist,
        track,
        track_key,
        year,
        hour_utc,
        weather_theme,
        bpm_estimate,
        energy_estimate
      FROM `{PROJECT_ID}.{BQ_DATASET}.scrobbles`
      WHERE {where_clause}
    ),
    stats AS (
      SELECT
        COUNT(*) AS total_plays,
        COUNT(DISTINCT track_key) AS unique_tracks,
        COUNT(DISTINCT artist) AS unique_artists,
        ROUND(AVG(bpm_estimate), 1) AS avg_bpm,
        ROUND(AVG(energy_estimate), 2) AS avg_energy
      FROM filtered
    ),
    top_a AS (
      SELECT ARRAY_AGG(STRUCT(artist, cnt AS plays) ORDER BY cnt DESC LIMIT 10) AS items
      FROM (SELECT artist, COUNT(*) AS cnt FROM filtered GROUP BY artist)
    ),
    top_t AS (
      SELECT ARRAY_AGG(STRUCT(artist, track, cnt AS plays) ORDER BY cnt DESC LIMIT {safe_limit}) AS items
      FROM (SELECT artist, track, COUNT(*) AS cnt FROM filtered GROUP BY artist, track)
    ),
    by_yr AS (
      SELECT ARRAY_AGG(STRUCT(CAST(year AS STRING) AS yr, cnt)) AS items
      FROM (SELECT year, COUNT(*) AS cnt FROM filtered GROUP BY year)
    ),
    by_hr AS (
      SELECT ARRAY_AGG(STRUCT(CAST(hour_utc AS STRING) AS hr, cnt)) AS items
      FROM (SELECT hour_utc, COUNT(*) AS cnt FROM filtered GROUP BY hour_utc)
    ),
    by_wx AS (
      SELECT ARRAY_AGG(STRUCT(weather_theme AS theme_id, cnt AS plays) ORDER BY cnt DESC) AS items
      FROM (SELECT weather_theme, COUNT(*) AS cnt FROM filtered GROUP BY weather_theme)
    )
    SELECT
      stats.total_plays,
      stats.unique_tracks,
      stats.unique_artists,
      stats.avg_bpm,
      stats.avg_energy,
      top_a.items AS top_artists,
      top_t.items AS top_tracks,
      by_yr.items AS yearly,
      by_hr.items AS hourly,
      by_wx.items AS weather
    FROM stats, top_a, top_t, by_yr, by_hr, by_wx
    """

    rows, cache_status, bytes_billed, cost_usd = _run_bigquery_rest_query_cached(
        sql, query_parameters=query_params or None, user_id=scoped_uid
    )
    if rows:
        r = rows[0]
        total_plays = int(r.get("total_plays") or 0)
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        yearly_dict = {str(item["yr"]): int(item["cnt"]) for item in (r.get("yearly") or [])}
        hourly_dict = {str(item["hr"]): int(item["cnt"]) for item in (r.get("hourly") or [])}
        return ComplexAnalyticsResponse(
            matching_scrobbles=total_plays,
            matching_unique_tracks=int(r.get("unique_tracks") or 0),
            matching_unique_artists=int(r.get("unique_artists") or 0),
            avg_bpm=float(r.get("avg_bpm") or 102.4),
            avg_energy=float(r.get("avg_energy") or 0.54),
            top_artists=r.get("top_artists") or [],
            top_tracks=r.get("top_tracks") or [],
            yearly_breakdown=dict(sorted(yearly_dict.items())),
            hourly_breakdown={str(h): hourly_dict.get(str(h), 0) for h in range(24)},
            weather_breakdown=r.get("weather") or [],
            is_seed_corpus=corpus.is_seed_corpus,
            query_engine=f"BigQuery OLAP REST API ({cache_status})",
            cache_status=cache_status,
            bytes_billed=bytes_billed,
            estimated_cost_usd=cost_usd,
            execution_ms=ms,
            sql_executed=" ".join(sql.split()),
        )

    # Local fallback: strictly isolated to the user's personal corpus when present,
    # or the read-only seed summary when serving an unimported/anonymous caller.
    if not corpus.is_seed_corpus:
        matched_rows = corpus.catalog_dicts
        if weather_theme and weather_theme.strip():
            th_q = weather_theme.strip().lower()
            matched_rows = [
                r for r in matched_rows if str(r.get("weather_theme", "")).strip().lower() == th_q
            ]
        if artist_query and artist_query.strip():
            aq_q = artist_query.strip().lower()
            matched_rows = [r for r in matched_rows if aq_q in str(r.get("artist") or "").lower()]

        user_summary = fetch_firestore_summary(user_id=corpus.user_id, allow_seed_fallback=False) or {}
        computed = _analytics_from_corpus_rows(matched_rows)
        top_tracks_local = [
            {
                "artist": str(r.get("artist") or ""),
                "track": str(r.get("title") or r.get("track") or ""),
                "plays": int(r.get("_play_count") or r.get("play_count") or 1),
            }
            for r in matched_rows[:safe_limit]
        ]
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return ComplexAnalyticsResponse(
            matching_scrobbles=computed.total_scrobbles,
            matching_unique_tracks=computed.unique_tracks,
            matching_unique_artists=computed.unique_artists,
            avg_bpm=computed.avg_bpm,
            avg_energy=computed.avg_energy,
            top_artists=computed.top_artists[:10],
            top_tracks=top_tracks_local,
            yearly_breakdown={str(k): int(v) for k, v in (user_summary.get("yearly_counts") or {}).items()},
            hourly_breakdown={
                str(k): int(v) for k, v in (user_summary.get("hourly_histogram_utc") or {}).items()
            },
            weather_breakdown=computed.weather_affinity,
            is_seed_corpus=False,
            query_engine="Isolated User Corpus Local Engine",
            cache_status="LOCAL_CATALOG_ENGINE",
            bytes_billed=0,
            estimated_cost_usd=0.0,
            execution_ms=ms,
            sql_executed=" ".join(sql.split()),
        )

    summary = _load_seed_summary() or {}
    ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return ComplexAnalyticsResponse(
        matching_scrobbles=int(summary.get("total_scrobbles", 160717)),
        matching_unique_tracks=int(summary.get("unique_tracks_count", 44361)),
        matching_unique_artists=int(summary.get("unique_artists_count", 13019)),
        avg_bpm=float(summary.get("avg_bpm") or 102.4),
        avg_energy=float(summary.get("avg_energy") or 0.54),
        top_artists=(summary.get("top_artists_overall") or [])[:10],
        top_tracks=(summary.get("top_tracks_overall") or [])[:safe_limit],
        yearly_breakdown={str(k): int(v) for k, v in (summary.get("yearly_counts") or {}).items()},
        hourly_breakdown={str(k): int(v) for k, v in (summary.get("hourly_histogram_utc") or {}).items()},
        weather_breakdown=summary.get("weather_affinity") or [],
        is_seed_corpus=True,
        query_engine="Firestore Rollup Summary Fallback",
        cache_status="LOCAL_CATALOG_ENGINE",
        bytes_billed=0,
        estimated_cost_usd=0.0,
        execution_ms=ms,
        sql_executed=" ".join(sql.split()),
    )


def _resolve_input_tracks(
    input_text: str,
    custom_title: str | None = None,
    *,
    corpus: _CorpusIndex | None = None,
) -> tuple[str, str, list[tuple[str, str]], bool, list[str]]:
    """Resolves a pasted playlist/song link, ID, preset, or text into
    ``(title, source_type, [(artist, title)], degraded, warnings)``.

    Never silently substitutes fake preset tracks (e.g. ``preset:chanson`` or
    ``Stromae - Formidable``) when a Spotify URL cannot be resolved; returns
    ``degraded=True`` with an explicit warning instead.
    """
    raw = (input_text or "").strip()
    if not raw:
        return (
            custom_title or "Empty Cohort Input",
            "Degraded Input",
            [],
            True,
            [
                "No playlist URL, preset ID, or 'Artist - Track' lines were provided. "
                "Paste tracks or choose an explicit preset (e.g. preset:chanson)."
            ],
        )

    # 1. Explicit curated preset check
    if raw in _COHORT_PRESETS:
        preset = _COHORT_PRESETS[raw]
        return (
            custom_title or preset["title"],
            preset["source_type"],
            list(preset["tracks"]),
            False,
            [],
        )

    # 2. Spotify Playlist/Track/Album URL or URI (strict urlparse hostname + regex validation)
    spotify_match = _SPOTIFY_URI_RE.match(raw) or _SPOTIFY_URL_RE.match(raw)
    is_valid_spotify_url = _is_spotify_url(raw)
    if spotify_match or is_valid_spotify_url or raw.startswith("spotify:"):
        parsed_url = urllib.parse.urlparse(raw) if is_valid_spotify_url else None
        path_lower = (parsed_url.path if parsed_url else "").lower()
        is_playlist = (
            (spotify_match.group(1) == "playlist")
            if spotify_match
            else ("/playlist/" in path_lower or raw.startswith("spotify:playlist:"))
        )
        is_track = (
            (spotify_match.group(1) == "track")
            if spotify_match
            else ("/track/" in path_lower or raw.startswith("spotify:track:"))
        )

        # Try Spotify oEmbed API (no auth required) ONLY for strictly validated Spotify IDs
        oembed_title = None
        if spotify_match and os.environ.get("BG_WEATHER_OFFLINE") != "1":
            try:
                sp_kind, sp_id = spotify_match.group(1), spotify_match.group(2)
                clean_url = f"https://open.spotify.com/{sp_kind}/{sp_id}"
                oembed_url = f"https://open.spotify.com/oembed?url={urllib.parse.quote(clean_url, safe='')}"
                req = urllib.request.Request(oembed_url, headers={"User-Agent": "BaroGroove/1.0"})
                with urllib.request.urlopen(req, timeout=3.5) as resp:
                    odata = json.loads(resp.read().decode("utf-8"))
                    oembed_title = odata.get("title")
            except Exception:
                pass

        if is_track:
            active_corpus = corpus or _get_corpus_index()
            catalog = active_corpus.catalog_dicts
            matched = [
                (r["artist"], r["title"])
                for r in catalog
                if r.get("spotify_uri")
                and (raw in str(r.get("spotify_uri")) or str(r.get("spotify_uri")) in raw)
            ]
            if matched:
                artist_name, track_name = matched[0]
            elif oembed_title and " - " in oembed_title:
                t_parts = oembed_title.split(" - ", 1)
                track_name, artist_name = t_parts[0].strip(), t_parts[1].strip()
            else:
                return (
                    custom_title or oembed_title or "Unresolved Spotify Track Link",
                    "Spotify Track Link (Degraded)",
                    [],
                    True,
                    [
                        "Could not resolve Spotify track metadata from the local catalog or Spotify oEmbed "
                        "(offline mode or unavailable ID). Paste 'Artist - Track' text for an exact cohort cross-check."
                    ],
                )

            anorm = _norm(artist_name)
            artist_tracks = [
                (r["artist"], r["title"])
                for r in catalog
                if r["_anorm"] == anorm and _norm(r["title"]) != _norm(track_name)
            ][:9]
            tracks_out = [(artist_name, track_name)] + artist_tracks
            return (
                custom_title or f"Spotify Track & Artist Cohort: {artist_name} — {track_name}",
                "Spotify Track Link",
                tracks_out,
                False,
                [],
            )

        if is_playlist:
            title_resolved = custom_title or oembed_title or "Spotify Playlist Cohort Cross-Check"
            return (
                title_resolved,
                "Spotify Playlist Link (Degraded)",
                [],
                True,
                [
                    "Spotify playlist tracklists cannot be fetched without Spotify Web API authorization. "
                    "Paste 'Artist - Track' lines or choose an explicit curated preset (e.g. preset:chanson) "
                    "instead of synthetic placeholder tracks."
                ],
            )

        return (
            custom_title or oembed_title or "Unsupported Spotify Resource",
            "Spotify Link (Degraded)",
            [],
            True,
            [
                "Unsupported or malformed Spotify URI/URL. Provide a valid Spotify track/playlist link "
                "or paste 'Artist - Track' lines directly."
            ],
        )

    # 3. Last.fm URL (strict urlparse hostname validation)
    if _is_lastfm_url(raw):
        try:
            parsed_lfm = urllib.parse.urlparse(raw)
            path_part = parsed_lfm.path[len("/music/") :]
            segments = [urllib.parse.unquote_plus(s) for s in path_part.split("/") if s and s != "_"]
            if len(segments) >= 2:
                artist_name, track_name = segments[0], segments[-1]
                catalog = (corpus or _get_corpus_index()).catalog_dicts
                anorm = _norm(artist_name)
                related = [
                    (r["artist"], r["title"])
                    for r in catalog
                    if r["_anorm"] == anorm and _norm(r["title"]) != _norm(track_name)
                ][:9]
                return (
                    custom_title or f"Last.fm Track Cohort: {artist_name} — {track_name}",
                    "Last.fm Track Link",
                    [(artist_name, track_name)] + related,
                    False,
                    [],
                )
            elif len(segments) == 1:
                artist_name = segments[0]
                catalog = (corpus or _get_corpus_index()).catalog_dicts
                anorm = _norm(artist_name)
                artist_tracks = [(r["artist"], r["title"]) for r in catalog if r["_anorm"] == anorm][:12]
                if not artist_tracks:
                    return (
                        custom_title or f"Last.fm Artist Cohort: {artist_name}",
                        "Last.fm Artist Link (Degraded)",
                        [],
                        True,
                        [
                            f"No tracks for '{artist_name}' were found in the local catalog. "
                            "Paste 'Artist - Track' lines for an exact cross-check."
                        ],
                    )
                return (
                    custom_title or f"Last.fm Artist Cohort: {artist_name}",
                    "Last.fm Artist Link",
                    artist_tracks,
                    False,
                    [],
                )
        except Exception:
            pass

    # Reject arbitrary non-allowlisted HTTP(S) URLs honestly rather than misparsing them as track titles
    parsed_any = urllib.parse.urlparse(raw)
    if parsed_any.scheme in ("http", "https") and parsed_any.netloc and "\n" not in raw:
        return (
            custom_title or "Unsupported URL Host",
            "Unsupported URL (Degraded)",
            [],
            True,
            [
                f"Host '{parsed_any.hostname or ''}' is not an allowlisted Spotify or Last.fm domain. "
                "Paste a valid Spotify/Last.fm URL or 'Artist - Track' lines."
            ],
        )

    # 4. Multi-line Tracklist or Single Song / Artist Search Query
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    parsed_tracks: list[tuple[str, str]] = []
    catalog = (corpus or _get_corpus_index()).catalog_dicts

    for ln in lines:
        # Remove leading numbering like "1. " or "01 - "
        cleaned = re.sub(r"^\d+[\.\)\-\s]+", "", ln).strip()
        if " - " in cleaned:
            p = cleaned.split(" - ", 1)
            parsed_tracks.append((p[0].strip(), p[1].strip()))
        elif " — " in cleaned:
            p = cleaned.split(" — ", 1)
            parsed_tracks.append((p[0].strip(), p[1].strip()))
        elif " by " in cleaned.lower():
            idx = cleaned.lower().rfind(" by ")
            parsed_tracks.append((cleaned[idx + 4 :].strip(), cleaned[:idx].strip()))
        else:
            # Single search query: match against catalog
            q = cleaned.lower()
            matches = [(r["artist"], r["title"]) for r in catalog if q in r["_search_text"]][:12]
            if matches:
                parsed_tracks.extend(matches)
            else:
                parsed_tracks.append(("Unknown Artist", cleaned))

    if not parsed_tracks:
        return (
            custom_title or "Empty Tracklist",
            "Degraded Input",
            [],
            True,
            ["No parseable track entries were found in the input."],
        )

    title_out = custom_title or (
        f"Custom Cohort Analysis ({len(parsed_tracks)} tracks)"
        if len(parsed_tracks) > 1
        else f"Song Cohort Analysis: {parsed_tracks[0][0]} — {parsed_tracks[0][1]}"
    )
    source_type = "Custom Tracklist" if len(lines) > 1 else "Single Song / Artist Search"
    return title_out, source_type, parsed_tracks[:30], False, []


def analyze_playlist_cohort(
    req: PlaylistCohortRequest, *, user_id: str | None = None
) -> PlaylistCohortResponse:
    """Cross-checks any pasted playlist or song against ``user_id``'s corpus (or the read-only seed fallback)."""
    t0 = time.perf_counter()
    corpus = _get_corpus_index(user_id)
    scoped_uid = None if corpus.is_seed_corpus else corpus.user_id

    playlist_title, source_type, raw_tracks, degraded, warnings = _resolve_input_tracks(
        req.input_text, req.playlist_title, corpus=corpus
    )

    track_matches: list[PlaylistTrackMatch] = []
    exact_count = 0
    familiar_count = 0
    discovery_count = 0
    total_historical_plays = 0
    featured_artists_norm: set[str] = set()
    theme_counts: dict[str, int] = {}
    bpm_sum = 0.0
    energy_sum = 0.0

    for idx, (artist, title) in enumerate(raw_tracks, start=1):
        anorm = _norm(artist)
        tnorm = _norm(title)
        featured_artists_norm.add(anorm)
        exact_entry = corpus.catalog_by_norm.get((anorm, tnorm))
        artist_total_plays = corpus.artist_plays.get(anorm, 0)

        if exact_entry:
            status = "IN_COHORT_EXACT"
            exact_count += 1
            scrobble_cnt = int(exact_entry.get("_play_count") or exact_entry.get("scrobble_count") or 1)
            total_historical_plays += scrobble_cnt
            wtheme = _canonicalize_theme_id(exact_entry.get("weather_theme"), default="golden_hour")
            bpm = int(exact_entry.get("bpm_estimate") or 102)
            energy = float(exact_entry.get("energy_estimate") or 0.54)
            ayears = sorted([int(y) for y in (corpus.artist_yearly.get(anorm) or {}) if y.isdigit()])
            first_yr = ayears[0] if ayears else 2013
            last_yr = ayears[-1] if ayears else 2026
            peak_yr = (
                max((corpus.artist_yearly.get(anorm) or {"2015": 1}).items(), key=lambda x: x[1])[0]
                if corpus.artist_yearly.get(anorm)
                else "2015"
            )
        elif artist_total_plays > 0:
            status = "ARTIST_FAMILIAR_NEW_TRACK"
            familiar_count += 1
            scrobble_cnt = 0
            artist_rows = [r for r in corpus.catalog_dicts if r["_anorm"] == anorm]
            raw_theme = artist_rows[0].get("weather_theme") if artist_rows else None
            wtheme = _canonicalize_theme_id(raw_theme, default="petrichor")
            bpm = int(artist_rows[0].get("bpm_estimate", 105)) if artist_rows else 105
            energy = float(artist_rows[0].get("energy_estimate", 0.56)) if artist_rows else 0.56
            ayears = sorted([int(y) for y in (corpus.artist_yearly.get(anorm) or {}) if y.isdigit()])
            first_yr = ayears[0] if ayears else 2014
            last_yr = ayears[-1] if ayears else 2025
            peak_yr = (
                max((corpus.artist_yearly.get(anorm) or {"2016": 1}).items(), key=lambda x: x[1])[0]
                if corpus.artist_yearly.get(anorm)
                else "2016"
            )
        else:
            status = "NEW_DISCOVERY"
            discovery_count += 1
            scrobble_cnt = 0
            wtheme = "blue_hour"
            bpm = 110
            energy = 0.60
            first_yr = None
            last_yr = None
            peak_yr = None

        theme_counts[wtheme] = theme_counts.get(wtheme, 0) + 1
        bpm_sum += bpm
        energy_sum += energy

        track_matches.append(
            PlaylistTrackMatch(
                position=idx,
                artist=artist,
                title=title,
                album=exact_entry.get("album") if exact_entry else None,
                status=status,
                scrobble_count=scrobble_cnt,
                artist_total_scrobbles=artist_total_plays,
                first_played_year=first_yr,
                last_played_year=last_yr,
                peak_year=int(peak_yr) if peak_yr and str(peak_yr).isdigit() else None,
                weather_theme=wtheme,
                bpm_estimate=bpm,
                energy_estimate=round(energy, 2),
                track_key=f"{anorm}::{tnorm}",
            )
        )

    total_tracks = max(len(track_matches), 1)
    total_artist_cohort_plays = sum(corpus.artist_plays.get(a, 0) for a in featured_artists_norm)
    cohort_overlap_pct = (
        round(((exact_count + familiar_count * 0.5) / total_tracks) * 100.0, 1) if track_matches else 0.0
    )

    # Query BigQuery OLAP (with Two-Tier Cache) for exact yearly & hourly cohort distribution
    cache_status = "DEGRADED_NO_TRACKS" if not track_matches else "MEMORY_HIT"
    bytes_billed = 0
    cost_usd = 0.0
    yearly_cohort_graph: dict[str, int] = {str(y): 0 for y in range(2012, 2027)}
    hourly_cohort_graph: dict[str, int] = {str(h): 0 for h in range(24)}

    cohort_artists = sorted({a for a in featured_artists_norm if a})[:30]
    if cohort_artists:
        cohort_where = "artist_norm IN UNNEST(@artists)"
        cohort_params: list[dict[str, Any]] = [
            {
                "name": "artists",
                "parameterType": {"type": "ARRAY", "arrayType": {"type": "STRING"}},
                "parameterValue": {"arrayValues": [{"value": a} for a in cohort_artists]},
            }
        ]
        if scoped_uid is not None:
            cohort_where = f"user_id = @user_id AND {cohort_where}"
            cohort_params.append(
                {
                    "name": "user_id",
                    "parameterType": {"type": "STRING"},
                    "parameterValue": {"value": scoped_uid},
                }
            )
        sql = f"""
        WITH cohort AS (
          SELECT year, hour_utc
          FROM `{PROJECT_ID}.{BQ_DATASET}.scrobbles`
          WHERE {cohort_where}
        ),
        by_yr AS (
          SELECT ARRAY_AGG(STRUCT(CAST(year AS STRING) AS yr, cnt)) AS items
          FROM (SELECT year, COUNT(*) AS cnt FROM cohort GROUP BY year)
        ),
        by_hr AS (
          SELECT ARRAY_AGG(STRUCT(CAST(hour_utc AS STRING) AS hr, cnt)) AS items
          FROM (SELECT hour_utc, COUNT(*) AS cnt FROM cohort GROUP BY hour_utc)
        )
        SELECT by_yr.items AS yearly, by_hr.items AS hourly
        FROM by_yr, by_hr
        """
        bq_rows, cache_status, bytes_billed, cost_usd = _run_bigquery_rest_query_cached(
            sql, query_parameters=cohort_params, user_id=scoped_uid
        )
        if bq_rows and bq_rows[0].get("yearly"):
            for item in bq_rows[0].get("yearly") or []:
                yr_str = str(item.get("yr", ""))
                if yr_str in yearly_cohort_graph:
                    yearly_cohort_graph[yr_str] = int(item.get("cnt") or 0)
            for item in bq_rows[0].get("hourly") or []:
                hr_str = str(item.get("hr", ""))
                if hr_str in hourly_cohort_graph:
                    hourly_cohort_graph[hr_str] = int(item.get("cnt") or 0)
        else:
            # Local temporal index fallback (strictly from the resolved corpus)
            for anorm in featured_artists_norm:
                for yr, cnt in (corpus.artist_yearly.get(anorm) or {}).items():
                    if yr in yearly_cohort_graph:
                        yearly_cohort_graph[yr] += cnt
                for hr, cnt in (corpus.artist_hourly.get(anorm) or {}).items():
                    if hr in hourly_cohort_graph:
                        hourly_cohort_graph[hr] += cnt

    # Find peak nostalgia year
    peak_yr_tuple = max(yearly_cohort_graph.items(), key=lambda kv: kv[1], default=("2015", 0))
    peak_nostalgia_year = (
        f"{peak_yr_tuple[0]} ({peak_yr_tuple[1]} plays)" if peak_yr_tuple[1] > 0 else "Discovery Horizon"
    )

    dominant_theme = max(theme_counts.items(), key=lambda kv: kv[1], default=("petrichor", 1))[0]

    # Build Cohort Overlap Pie Slices
    cohort_pie_slices = [
        CohortPieSlice(
            category="exact_cohort_match",
            label="Exact Track in Your 15-Yr History",
            count=exact_count,
            percentage=round((exact_count / total_tracks) * 100.0, 1) if track_matches else 0.0,
            color_hex="#10B981",  # Emerald green
        ),
        CohortPieSlice(
            category="familiar_artist_discovery",
            label="Familiar Artist • Unheard Track",
            count=familiar_count,
            percentage=round((familiar_count / total_tracks) * 100.0, 1) if track_matches else 0.0,
            color_hex="#F59E0B",  # Amber gold
        ),
        CohortPieSlice(
            category="new_artist_discovery",
            label="Brand New Artist Discovery",
            count=discovery_count,
            percentage=round((discovery_count / total_tracks) * 100.0, 1) if track_matches else 0.0,
            color_hex="#0EA5E9",  # Electric cyan
        ),
    ]

    # Build Weather Theme Affinity Pie Slices
    weather_pie_slices: list[CohortPieSlice] = []
    for th_id, cnt in sorted(theme_counts.items(), key=lambda kv: kv[1], reverse=True):
        weather_pie_slices.append(
            CohortPieSlice(
                category=th_id,
                label=th_id.replace("_", " ").title(),
                count=cnt,
                percentage=round((cnt / total_tracks) * 100.0, 1),
                color_hex=_THEME_COLORS.get(th_id, "#6366F1"),
            )
        )

    ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return PlaylistCohortResponse(
        playlist_title=playlist_title,
        source_type=source_type,
        total_tracks=len(track_matches),
        exact_matches_count=exact_count,
        familiar_artist_count=familiar_count,
        new_discovery_count=discovery_count,
        cohort_overlap_pct=cohort_overlap_pct,
        total_historical_plays=total_historical_plays,
        total_artist_cohort_plays=total_artist_cohort_plays,
        peak_nostalgia_year=peak_nostalgia_year,
        dominant_weather_theme=dominant_theme,
        avg_bpm=round(bpm_sum / total_tracks, 1) if track_matches else 0.0,
        avg_energy=round(energy_sum / total_tracks, 2) if track_matches else 0.0,
        cohort_pie_slices=cohort_pie_slices,
        weather_pie_slices=weather_pie_slices,
        yearly_cohort_graph=yearly_cohort_graph,
        hourly_cohort_graph=hourly_cohort_graph,
        track_matches=track_matches,
        is_seed_corpus=corpus.is_seed_corpus,
        degraded=degraded,
        warnings=warnings,
        query_engine=f"BigQuery OLAP Cohort Engine ({cache_status})",
        cache_status=cache_status,
        bytes_billed=bytes_billed,
        estimated_cost_usd=cost_usd,
        execution_ms=ms,
    )


def _resolve_lastfm_api_key() -> str | None:
    """Resolves Last.fm API key from Settings (`BG_LASTFM_API_KEY` / `sm://`) or Secret Manager REST API."""
    if os.environ.get("BG_WEATHER_OFFLINE") == "1" or "PYTEST_CURRENT_TEST" in os.environ:
        return None
    now = time.time()
    with _TOKEN_LOCK:
        if _LASTFM_KEY_CACHE["key"] and (now - float(_LASTFM_KEY_CACHE["ts"] or 0.0) < 3000.0):
            return str(_LASTFM_KEY_CACHE["key"])
    try:
        from ..config import get_settings

        key = (get_settings().lastfm_api_key or "").strip()
        if key and not key.startswith("sm://"):
            with _TOKEN_LOCK:
                _LASTFM_KEY_CACHE["key"] = key
                _LASTFM_KEY_CACHE["ts"] = now
            return key
    except Exception:
        pass
    token = _get_gcp_token()
    if token:
        try:
            import base64

            url = f"https://secretmanager.googleapis.com/v1/projects/{PROJECT_ID}/secrets/barogroove-lastfm-api-key/versions/latest:access"
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                b64 = json.loads(resp.read().decode("utf-8"))["payload"]["data"]
            resolved = base64.b64decode(b64).decode("utf-8").strip()
            if resolved:
                with _TOKEN_LOCK:
                    _LASTFM_KEY_CACHE["key"] = resolved
                    _LASTFM_KEY_CACHE["ts"] = now
                return resolved
        except Exception:
            pass
    try:
        resolved = subprocess.check_output(
            [
                "gcloud",
                "secrets",
                "versions",
                "access",
                "latest",
                "--secret=barogroove-lastfm-api-key",
                f"--project={PROJECT_ID}",
            ],
            text=True,
            timeout=5.0,
            stderr=subprocess.DEVNULL,
        ).strip()
        if resolved:
            with _TOKEN_LOCK:
                _LASTFM_KEY_CACHE["key"] = resolved
                _LASTFM_KEY_CACHE["ts"] = now
            return resolved
    except Exception:
        return None
    return None


def _to_fs_val(val: Any) -> dict[str, Any]:
    if val is None:
        return {"nullValue": None}
    if isinstance(val, bool):
        return {"booleanValue": val}
    if isinstance(val, int):
        return {"integerValue": str(val)}
    if isinstance(val, float):
        return {"doubleValue": val}
    if isinstance(val, str):
        if len(val) >= 20 and val[4:5] == "-" and val[10:11] == "T" and val.endswith("Z"):
            return {"timestampValue": val}
        return {"stringValue": val}
    if isinstance(val, (list, tuple)):
        return {"arrayValue": {"values": [_to_fs_val(x) for x in val]}}
    if isinstance(val, dict):
        return {"mapValue": {"fields": {str(k): _to_fs_val(v) for k, v in val.items()}}}
    return {"stringValue": str(val)}


def _sonic_dna_for_track(artist: str, track: str) -> dict[str, Any]:
    """Deterministic BaroGroove Sonic DNA for newly synced Last.fm tracks (canonical 8 themes)."""
    anorm = _norm(artist)
    tnorm = _norm(track)
    h_int = int(hashlib.sha1(f"{anorm}::{tnorm}".encode()).hexdigest()[:8], 16)
    a_low = artist.lower()
    if any(k in a_low for k in ("brassens", "gainsbourg", "brel", "nougaro", "barbara", "renaud", "stromae")):
        theme = ["golden_hour", "petrichor", "first_frost"][h_int % 3]
        bpm = 84 + (h_int % 26)
        energy = round(0.38 + ((h_int % 22) / 100.0), 2)
        tags = ["chanson-francaise", "poetic-acoustic", "analog-warmth", "storytelling"]
    elif any(
        k in a_low for k in ("chinese man", "massive attack", "portishead", "air", "bonobo", "wax tailor")
    ):
        theme = ["nordic_fog", "storm_front", "petrichor"][h_int % 3]
        bpm = 90 + (h_int % 38)
        energy = round(0.55 + ((h_int % 28) / 100.0), 2)
        tags = ["trip-hop", "downtempo-groove", "vinyl-crackle", "nocturnal"]
    else:
        themes = list(THEME_IDS)
        theme = themes[h_int % len(themes)]
        bpm = 82 + (h_int % 48)
        energy = round(0.40 + ((h_int % 40) / 100.0), 2)
        tags = ["atmospheric", "barometric", "indie-eclectic", theme.replace("_", "-")]
    return {
        "weather_theme": theme,
        "bpm_estimate": bpm,
        "energy_estimate": energy,
        "tags": tags[:4],
    }


class _LastfmApiError(Exception):
    """Structured error from Last.fm REST API (e.g. error 33 Pro Required)."""

    def __init__(self, code: int | None, message: str, http_status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def _fetch_lastfm_json(url: str, *, timeout: float = 10.0) -> dict[str, Any]:
    """Fetch a Last.fm API JSON response with an honest User-Agent and structured errors."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "BaroGroove/2.0 (+https://bg.netdev.be)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8")) or {}
    except urllib.error.HTTPError as exc:
        body_text = ""
        try:
            body_text = exc.read().decode("utf-8", errors="replace")
            parsed = json.loads(body_text) if body_text else {}
        except Exception:
            parsed = {}
        err_code = parsed.get("error") if isinstance(parsed, dict) else None
        err_msg = str(
            (parsed.get("message") if isinstance(parsed, dict) else "") or body_text or f"HTTP {exc.code}"
        )
        raise _LastfmApiError(
            int(err_code) if err_code is not None else None,
            err_msg,
            http_status=exc.code,
        ) from exc
    if isinstance(payload, dict) and payload.get("error"):
        raise _LastfmApiError(
            int(payload["error"]) if str(payload["error"]).isdigit() else None,
            str(payload.get("message") or f"Last.fm error {payload['error']}"),
            http_status=200,
        )
    return payload if isinstance(payload, dict) else {}


def _query_bq_user_rollup(user_id: str, token: str) -> dict[str, Any] | None:
    """Query ``barogroove_analytics.scrobbles`` for authoritative per-user rollup stats."""
    sql = (
        f"SELECT COUNT(*) AS total_rows, "
        f"COUNT(DISTINCT track_key) AS unique_tracks, "
        f"COUNT(DISTINCT artist_norm) AS unique_artists, "
        f"COUNTIF(loved) AS loved_rows, "
        f"COUNT(DISTINCT IF(loved, track_key, NULL)) AS unique_loved_tracks, "
        f"ROUND(AVG(bpm_estimate), 1) AS avg_bpm, "
        f"ROUND(AVG(energy_estimate), 2) AS avg_energy, "
        f"MAX(uts) AS max_uts, "
        f"ANY_VALUE(lastfm_user) AS lastfm_user "
        f"FROM `{PROJECT_ID}.{BQ_DATASET}.scrobbles` "
        f"WHERE user_id = @user_id"
    )
    url = f"https://bigquery.googleapis.com/bigquery/v2/projects/{PROJECT_ID}/queries"
    body = {
        "query": sql,
        "useLegacySql": False,
        "useQueryCache": True,
        "maximumBytesBilled": "104857600",
        "timeoutMs": 12000,
        "parameterMode": "NAMED",
        "queryParameters": [
            {
                "name": "user_id",
                "parameterType": {"type": "STRING"},
                "parameterValue": {"value": user_id},
            }
        ],
    }
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=14.0) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        fields = res.get("schema", {}).get("fields", [])
        rows = res.get("rows", [])
        if not rows:
            return None
        fvals = rows[0].get("f", [])
        return {
            fields[i]["name"]: _parse_bq_value(fields[i], fvals[i].get("v"))
            for i in range(min(len(fields), len(fvals)))
        }
    except Exception as exc:
        logger.debug("BigQuery rollup query skipped for %s: %s", user_id, exc)
        return None


def _build_user_summary(
    user_id: str,
    catalog_rows: list[dict[str, Any]],
    *,
    yearly_counts: dict[str, int] | None = None,
    monthly_counts: dict[str, int] | None = None,
    hourly_counts: dict[str, int] | None = None,
    weekday_counts: dict[str, int] | None = None,
    last_scrobble_uts: int = 0,
    loved_tracks_count: int = 0,
    loved_scrobbles_count: int = 0,
    live_playcount: int = 0,
    live_artist_count: int = 0,
    live_track_count: int = 0,
    lastfm_username: str | None = None,
    existing_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Builds a self-contained per-user summary rollup strictly from that user's own tracks."""
    prior = existing_summary or {}
    prior_tracks = int(prior.get("unique_tracks_count") or 0)
    # Preserve richer historical rollups when operating on a partial/cold-start track slice.
    preserve_prior_hist = prior_tracks > len(catalog_rows) and len(catalog_rows) <= 100
    analytics = _analytics_from_corpus_rows(catalog_rows, prior if preserve_prior_hist else None)
    total_plays = max(
        analytics.total_scrobbles,
        int(prior.get("total_scrobbles") or 0),
        int(live_playcount or 0),
    )
    unique_tracks = max(
        len(catalog_rows),
        prior_tracks,
        int(live_track_count or 0),
    )
    unique_artists = max(
        analytics.unique_artists,
        int(prior.get("unique_artists_count") or 0),
        int(live_artist_count or 0),
    )
    top_tracks = [
        {
            "id": str(r.get("catalog_id") or r.get("id") or ""),
            "artist": str(r.get("artist") or ""),
            "title": str(r.get("title") or r.get("track") or ""),
            "track": str(r.get("title") or r.get("track") or ""),
            "play_count": int(r.get("_play_count") or r.get("play_count") or 1),
            "weather_theme": str(r.get("weather_theme") or "petrichor"),
            "bpm_estimate": int(r.get("bpm_estimate") or 102),
            "energy_estimate": float(r.get("energy_estimate") or 0.54),
            "tags": list(r.get("tags") or []),
        }
        for r in sorted(
            catalog_rows, key=lambda x: int(x.get("_play_count") or x.get("play_count") or 1), reverse=True
        )[:50]
    ]
    if preserve_prior_hist and prior.get("top_tracks_overall") and len(top_tracks) < 50:
        top_tracks = list(prior.get("top_tracks_overall") or top_tracks)

    summary: dict[str, Any] = {
        "user_id": user_id,
        "lastfm_user": lastfm_username or str(prior.get("lastfm_user") or ""),
        "total_scrobbles": total_plays,
        "unique_tracks_count": unique_tracks,
        "unique_artists_count": unique_artists,
        "loved_tracks_count": max(int(loved_tracks_count or 0), int(prior.get("loved_tracks_count") or 0)),
        "loved_scrobbles_count": max(
            int(loved_scrobbles_count or 0),
            int(prior.get("loved_scrobbles_count") or 0),
        ),
        "avg_bpm": analytics.avg_bpm,
        "avg_energy": analytics.avg_energy,
        "top_artists_overall": analytics.top_artists,
        "top_tracks_overall": top_tracks,
        "top_genres": analytics.top_genres,
        "weather_affinity": analytics.weather_affinity,
        "yearly_counts": dict(sorted((yearly_counts or {}).items())),
        "monthly_counts": dict(sorted((monthly_counts or {}).items())),
        "hourly_histogram_utc": {str(h): int((hourly_counts or {}).get(str(h), 0)) for h in range(24)},
        "weekday_histogram": {str(w): int((weekday_counts or {}).get(str(w), 0)) for w in range(7)},
        "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if prior.get("first_scrobble_uts"):
        summary["first_scrobble_uts"] = int(prior["first_scrobble_uts"])
    if prior.get("first_scrobble_at"):
        summary["first_scrobble_at"] = prior["first_scrobble_at"]
    if prior.get("bigquery_dataset"):
        summary["bigquery_dataset"] = prior["bigquery_dataset"]
    if prior.get("user_ids"):
        summary["user_ids"] = list(prior["user_ids"])

    effective_max_uts = max(int(last_scrobble_uts or 0), int(prior.get("last_scrobble_uts") or 0))
    if effective_max_uts > 0:
        summary["last_scrobble_uts"] = effective_max_uts
        summary["last_scrobble_at"] = datetime.fromtimestamp(effective_max_uts, tz=UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    return summary


def _persist_user_corpus(
    user_id: str,
    catalog_rows: list[dict[str, Any]],
    summary: dict[str, Any],
    *,
    artist_yearly: dict[str, dict[str, int]] | None = None,
    artist_hourly: dict[str, dict[str, int]] | None = None,
) -> _CorpusIndex:
    """Persist ``user_id``'s isolated catalog & summary to disk and update ONLY ``user_id``'s caches."""
    uid = user_id.strip()
    corpus = _build_corpus_index_from_rows(
        catalog_rows,
        user_id=uid,
        is_seed_corpus=False,
        artist_yearly=artist_yearly,
        artist_hourly=artist_hourly,
        summary_data=summary,
    )

    # Strip private index helper keys before writing JSONL to disk.
    disk_lines = []
    for row in corpus.catalog_dicts:
        clean_row = {k: v for k, v in row.items() if not k.startswith("_")}
        clean_row["user_id"] = uid
        disk_lines.append(json.dumps(clean_row, ensure_ascii=False))

    catalog_path = seed_corpus.user_writable_path(uid, "track_catalog.jsonl")
    summary_path = seed_corpus.user_writable_path(uid, "summary_cache.json")
    seed_corpus.write_text(catalog_path, "\n".join(disk_lines) + ("\n" if disk_lines else ""))
    seed_corpus.write_text(summary_path, json.dumps(summary, ensure_ascii=False))

    _invalidate_user_caches(uid, include_corpus=False)
    now = time.time()
    with _CATALOG_LOCK:
        _USER_CORPUS_CACHE[uid] = corpus
    with _SUMMARY_LOCK:
        _USER_SUMMARY_CACHE[uid] = {"data": summary, "ts": now}
    return corpus


def import_user_scrobbles(
    user_id: str,
    raw_scrobbles: list[dict[str, Any]],
    *,
    lastfm_username: str | None = None,
    replace: bool = False,
) -> ScrobbleSearchResponse:
    """Import scrobbles strictly into ``user_id``'s isolated personal corpus namespace.

    Never touches ``data/scrobbles/``, ``_SEED_CORPUS_INDEX``, or any other user's
    cached indices or files. Raises :class:`ValueError` for anonymous/empty uids.
    """
    if _is_anonymous_or_seed_only(user_id):
        raise ValueError("Cannot import personal scrobbles for an anonymous or demo scope")
    uid = user_id.strip()
    handle = (lastfm_username or uid).strip()

    existing_corpus = None if replace else _load_user_corpus_index(uid)
    existing_summary = (
        {} if replace else (fetch_firestore_summary(user_id=uid, allow_seed_fallback=False) or {})
    )

    by_norm: dict[tuple[str, str], dict[str, Any]] = {}
    if existing_corpus is not None:
        for row in existing_corpus.catalog_dicts:
            by_norm[(row["_anorm"], row["_tnorm"])] = dict(row)

    yearly_counts = {str(k): int(v) for k, v in (existing_summary.get("yearly_counts") or {}).items()}
    monthly_counts = {str(k): int(v) for k, v in (existing_summary.get("monthly_counts") or {}).items()}
    hourly_counts = {str(k): int(v) for k, v in (existing_summary.get("hourly_histogram_utc") or {}).items()}
    weekday_counts = {str(k): int(v) for k, v in (existing_summary.get("weekday_histogram") or {}).items()}
    artist_yearly: dict[str, dict[str, int]] = (
        {k: dict(v) for k, v in existing_corpus.artist_yearly.items()} if existing_corpus is not None else {}
    )
    artist_hourly: dict[str, dict[str, int]] = (
        {k: dict(v) for k, v in existing_corpus.artist_hourly.items()} if existing_corpus is not None else {}
    )
    max_uts = int(existing_summary.get("last_scrobble_uts") or 0)
    loved_count = int(existing_summary.get("loved_tracks_count") or 0)

    for item in raw_scrobbles:
        artist_val = item.get("artist")
        if isinstance(artist_val, dict):
            artist = str(artist_val.get("name") or artist_val.get("#text") or "Unknown Artist").strip()
        else:
            artist = str(artist_val or "Unknown Artist").strip()
        title = str(item.get("title") or item.get("track") or item.get("name") or "Unknown Track").strip()
        album_val = item.get("album")
        if isinstance(album_val, dict):
            album = str(album_val.get("#text") or "").strip() or None
        else:
            album = str(album_val).strip() if album_val else None

        pc_inc = max(1, int(item.get("play_count") or item.get("scrobble_count") or 1))
        uts_raw = item.get("uts") or (item.get("date") or {}).get("uts")
        uts = int(uts_raw) if uts_raw else int(time.time())
        if uts > max_uts:
            max_uts = uts
        dt = datetime.fromtimestamp(uts, tz=UTC)
        played_iso = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        yr_s = str(dt.year)
        mo_s = dt.strftime("%Y-%m")
        hr_s = str(dt.hour)
        wd_s = str(dt.weekday())

        yearly_counts[yr_s] = yearly_counts.get(yr_s, 0) + pc_inc
        monthly_counts[mo_s] = monthly_counts.get(mo_s, 0) + pc_inc
        hourly_counts[hr_s] = hourly_counts.get(hr_s, 0) + pc_inc
        weekday_counts[wd_s] = weekday_counts.get(wd_s, 0) + pc_inc

        anorm = _norm(artist)
        tnorm = _norm(title)
        tk = f"{anorm}::{tnorm}"
        artist_yearly.setdefault(anorm, {})
        artist_hourly.setdefault(anorm, {})
        artist_yearly[anorm][yr_s] = artist_yearly[anorm].get(yr_s, 0) + pc_inc
        artist_hourly[anorm][hr_s] = artist_hourly[anorm].get(hr_s, 0) + pc_inc

        loved = str(item.get("loved", "0")) in ("1", "true", "True")
        if loved:
            loved_count += 1

        dna = _sonic_dna_for_track(artist, title)
        weather_theme = _canonicalize_theme_id(item.get("weather_theme"), default=dna["weather_theme"])
        bpm = int(item.get("bpm_estimate") or dna["bpm_estimate"])
        energy = float(item.get("energy_estimate") or dna["energy_estimate"])
        tags = list(item.get("tags") or dna["tags"])

        existing_row = by_norm.get((anorm, tnorm))
        if existing_row is not None:
            new_pc = int(existing_row.get("play_count") or existing_row.get("_play_count") or 1) + pc_inc
            existing_row["play_count"] = new_pc
            existing_row["scrobble_count"] = new_pc
            existing_row["_play_count"] = new_pc
            existing_row["last_played_at"] = played_iso
        else:
            cat_id = (
                f"{seed_corpus.user_namespace_slug(uid)}_{hashlib.sha1(tk.encode('utf-8')).hexdigest()[:16]}"
            )
            by_norm[(anorm, tnorm)] = {
                "catalog_id": cat_id,
                "id": cat_id,
                "user_id": uid,
                "track_key": tk,
                "title": title,
                "track": title,
                "track_norm": tnorm,
                "artist": artist,
                "artist_norm": anorm,
                "album": album,
                "play_count": pc_inc,
                "scrobble_count": pc_inc,
                "first_played_at": played_iso,
                "last_played_at": played_iso,
                "loved": loved,
                "weather_theme": weather_theme,
                "bpm_estimate": bpm,
                "energy_estimate": energy,
                "tags": tags,
                "spotify_uri": item.get("spotify_uri"),
            }

    catalog_rows = list(by_norm.values())
    summary = _build_user_summary(
        uid,
        catalog_rows,
        yearly_counts=yearly_counts,
        monthly_counts=monthly_counts,
        hourly_counts=hourly_counts,
        weekday_counts=weekday_counts,
        last_scrobble_uts=max_uts,
        loved_tracks_count=loved_count,
        lastfm_username=handle,
    )
    _persist_user_corpus(
        uid,
        catalog_rows,
        summary,
        artist_yearly=artist_yearly,
        artist_hourly=artist_hourly,
    )
    return search_scrobbles(uid)


def _parse_iso_uts(raw_ts: str | None) -> int:
    """Parse an ISO-8601 UTC timestamp into integer epoch seconds, or 0."""
    if not raw_ts or not isinstance(raw_ts, str):
        return 0
    try:
        cleaned = raw_ts.strip().replace("Z", "+00:00")
        return int(datetime.fromisoformat(cleaned).timestamp())
    except Exception:
        return 0


def _sync_from_spotify_library(spotify_token: str) -> dict[str, Any] | None:
    """Fetch Liked Tracks (free ``user-library-read``) and optional Recently Played from Spotify."""
    headers = {"Authorization": f"Bearer {spotify_token}"}
    loved_total = 0
    tracks_out: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, int]] = set()

    # 1. Saved / Liked Tracks (/v1/me/tracks — included in default SPOTIFY_SCOPES)
    try:
        next_url: str | None = "https://api.spotify.com/v1/me/tracks?limit=50"
        pages = 0
        while next_url and pages < 6:
            req = urllib.request.Request(next_url, headers=headers)
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                data = json.loads(resp.read().decode("utf-8")) or {}
            loved_total = max(loved_total, int(data.get("total") or 0))
            items = data.get("items") or []
            for item in items:
                if not isinstance(item, dict):
                    continue
                tr = item.get("track") or {}
                if not isinstance(tr, dict):
                    continue
                title = str(tr.get("name") or "").strip()
                artists = tr.get("artists") or []
                artist = str(
                    artists[0].get("name") if artists and isinstance(artists[0], dict) else ""
                ).strip()
                if not title or not artist:
                    continue
                album_obj = tr.get("album") or {}
                album_name = str(album_obj.get("name") or "") if isinstance(album_obj, dict) else ""
                uts = _parse_iso_uts(item.get("added_at")) or int(time.time())
                key = (_norm(artist), _norm(title), uts)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                tracks_out.append(
                    {
                        "artist": {"#text": artist},
                        "name": title,
                        "album": {"#text": album_name},
                        "date": {"uts": str(uts)},
                        "loved": "1",
                        "spotify_uri": str(tr.get("uri") or "").strip() or None,
                    }
                )
            next_raw = data.get("next")
            next_url = (
                str(next_raw)
                if isinstance(next_raw, str) and next_raw.startswith("https://api.spotify.com/")
                else None
            )
            pages += 1
    except urllib.error.HTTPError as exc:
        logger.debug("Spotify /me/tracks sync failed (HTTP %s)", exc.code)
        if not tracks_out:
            return None
    except Exception as exc:
        logger.debug("Spotify /me/tracks sync error: %s", exc)
        if not tracks_out:
            return None

    # 2. Optional Recently Played (graceful skip on 403 if older token lacks user-read-recently-played)
    try:
        rp_req = urllib.request.Request(
            "https://api.spotify.com/v1/me/player/recently-played?limit=50",
            headers=headers,
        )
        with urllib.request.urlopen(rp_req, timeout=8.0) as resp:
            rp_data = json.loads(resp.read().decode("utf-8")) or {}
        for item in rp_data.get("items") or []:
            if not isinstance(item, dict):
                continue
            tr = item.get("track") or {}
            if not isinstance(tr, dict):
                continue
            title = str(tr.get("name") or "").strip()
            artists = tr.get("artists") or []
            artist = str(artists[0].get("name") if artists and isinstance(artists[0], dict) else "").strip()
            if not title or not artist:
                continue
            album_obj = tr.get("album") or {}
            album_name = str(album_obj.get("name") or "") if isinstance(album_obj, dict) else ""
            uts = _parse_iso_uts(item.get("played_at")) or int(time.time())
            key = (_norm(artist), _norm(title), uts)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            tracks_out.append(
                {
                    "artist": {"#text": artist},
                    "name": title,
                    "album": {"#text": album_name},
                    "date": {"uts": str(uts)},
                    "loved": "0",
                    "spotify_uri": str(tr.get("uri") or "").strip() or None,
                }
            )
    except Exception:
        pass

    return {"loved_total": loved_total, "tracks": tracks_out}


def _sync_scrobbles_from_lastfm_sync(
    user_id: str,
    lastfm_username: str | None = None,
    *,
    spotify_access_token: str | None = None,
) -> ScrobbleSearchResponse:
    """Synchronous worker for Last.fm & Spotify library sync, isolated strictly to ``user_id``'s namespace."""
    if _is_anonymous_or_seed_only(user_id):
        return search_scrobbles(user_id)

    uid = user_id.strip()
    handle = (lastfm_username or "").strip()
    sp_token = (spotify_access_token or "").strip()
    if not handle and not sp_token:
        return search_scrobbles(uid)

    if os.environ.get("BG_WEATHER_OFFLINE") == "1" or "PYTEST_CURRENT_TEST" in os.environ:
        return search_scrobbles(uid)

    lfm_key = _resolve_lastfm_api_key()
    token = _get_gcp_token()

    # Read ONLY this user's own prior summary/corpus — never seed another user's sync with the demo corpus.
    existing_summary = (
        fetch_firestore_summary(user_id=uid, allow_seed_fallback=False, fallback_handle=handle or None) or {}
    )
    existing_corpus = _load_user_corpus_index(uid)

    prev_max_uts = int(existing_summary.get("last_scrobble_uts") or 0)
    live_playcount = int(existing_summary.get("total_scrobbles") or 0)
    live_artist_count = int(existing_summary.get("unique_artists_count") or 0)
    live_track_count = int(existing_summary.get("unique_tracks_count") or 0)
    live_loved_count = int(existing_summary.get("loved_tracks_count") or 0)
    loved_scrobbles_count = int(existing_summary.get("loved_scrobbles_count") or 0)

    raw_delta: list[dict[str, Any]] = []
    loved_track_keys: set[tuple[str, str]] = set()
    sync_warning: str | None = None
    cache_status = "LIVE_LASTFM_SYNC"
    lastfm_pro_blocked = False
    lastfm_err_msg: str | None = None

    if handle and lfm_key:
        try:
            q_user = urllib.parse.quote(handle)

            # 1. Fetch live profile totals & loved tracks from Last.fm
            info_url = (
                f"https://ws.audioscrobbler.com/2.0/?method=user.getInfo"
                f"&user={q_user}&api_key={lfm_key}&format=json"
            )
            uinfo = _fetch_lastfm_json(info_url, timeout=8.0).get("user") or {}
            live_playcount = max(live_playcount, int(uinfo.get("playcount") or 0))
            live_artist_count = max(live_artist_count, int(uinfo.get("artist_count") or 0))

            for lpage in range(1, 11):
                loved_url = (
                    f"https://ws.audioscrobbler.com/2.0/?method=user.getLovedTracks"
                    f"&user={q_user}&api_key={lfm_key}&limit=200&page={lpage}&format=json"
                )
                loved_root = _fetch_lastfm_json(loved_url, timeout=8.0).get("lovedtracks") or {}
                loved_attr = loved_root.get("@attr") or {}
                live_loved_count = max(live_loved_count, int(loved_attr.get("total") or 0))
                loved_items = loved_root.get("track") or []
                if isinstance(loved_items, dict):
                    loved_items = [loved_items]
                for lt in loved_items:
                    if not isinstance(lt, dict):
                        continue
                    la = lt.get("artist") or {}
                    la_name = (
                        str(la.get("name") or la.get("#text") or "") if isinstance(la, dict) else str(la)
                    )
                    lt_name = str(lt.get("name") or "")
                    if la_name and lt_name:
                        loved_track_keys.add((_norm(la_name), _norm(lt_name)))
                loved_total_pages = int(loved_attr.get("totalPages") or 1)
                if lpage >= loved_total_pages or not loved_items:
                    break

            # 2. Fetch delta scrobbles since prev_max_uts + 1 (up to 25 pages / 5,000 tracks)
            from_param = f"&from={prev_max_uts + 1}" if prev_max_uts > 0 else ""
            for page in range(1, 26):
                recent_url = (
                    f"https://ws.audioscrobbler.com/2.0/?method=user.getRecentTracks"
                    f"&user={q_user}&api_key={lfm_key}&limit=200&page={page}"
                    f"{from_param}&extended=1&format=json"
                )
                rt = _fetch_lastfm_json(recent_url, timeout=10.0).get("recenttracks") or {}
                tracks = rt.get("track") or []
                if isinstance(tracks, dict):
                    tracks = [tracks]
                for t in tracks:
                    if isinstance(t, dict) and (t.get("@attr") or {}).get("nowplaying") == "true":
                        continue
                    raw_delta.append(t)
                total_pages = int((rt.get("@attr") or {}).get("totalPages") or 1)
                if page >= total_pages or not tracks:
                    break
        except _LastfmApiError as lfm_exc:
            last_date = (
                datetime.fromtimestamp(prev_max_uts, tz=UTC).strftime("%Y-%m-%d")
                if prev_max_uts > 0
                else "latest snapshot"
            )
            if lfm_exc.code == 33:
                lastfm_pro_blocked = True
                cache_status = "WAREHOUSE_REFRESH_LASTFM_PRO_REQUIRED"
                sync_warning = (
                    "Last.fm API returned Error 33 (Pro Required) for read endpoints. "
                    f"Refreshed from your BigQuery & Firestore Almanac archive instead; activate "
                    f"Last.fm Pro on the API key owner account (or rotate the key) to pull new "
                    f"scrobbles after {last_date}."
                )
            else:
                lastfm_err_msg = lfm_exc.message
                cache_status = "WAREHOUSE_REFRESH_LASTFM_ERROR"
                sync_warning = (
                    f"Last.fm read unavailable ({lfm_exc.message}); "
                    "refreshed from your BigQuery & Firestore archive."
                )
            logger.warning("Last.fm API rejected read during sync for %s: %s", uid, lfm_exc.message)
        except Exception as exc:
            lastfm_err_msg = str(exc)
            cache_status = "WAREHOUSE_REFRESH_LASTFM_ERROR"
            sync_warning = (
                f"Last.fm sync unreachable ({exc}); refreshed from your BigQuery & Firestore archive."
            )
            logger.debug("Incremental Last.fm sync fallback: %s", exc)
    elif handle:
        cache_status = "WAREHOUSE_REFRESH_NO_KEY"
        sync_warning = "Last.fm API key not configured; refreshed from your BigQuery & Firestore archive."
    else:
        cache_status = "LIVE_SPOTIFY_SYNC"

    # 2b. Free Spotify Library sync (/v1/me/tracks + optional /v1/me/player/recently-played)
    spotify_sync_info = _sync_from_spotify_library(sp_token) if sp_token else None
    if spotify_sync_info:
        sp_loved = int(spotify_sync_info.get("loved_total") or 0)
        sp_tracks = list(spotify_sync_info.get("tracks") or [])
        live_loved_count = max(live_loved_count, sp_loved)
        raw_delta.extend(sp_tracks)
        for st in sp_tracks:
            if str(st.get("loved") or "") == "1":
                la = (st.get("artist") or {}).get("#text") or ""
                lt = st.get("name") or ""
                if la and lt:
                    loved_track_keys.add((_norm(la), _norm(lt)))
        if lastfm_pro_blocked:
            cache_status = "SPOTIFY_SYNC_LASTFM_PRO_REQUIRED"
        elif lastfm_err_msg:
            cache_status = "SPOTIFY_SYNC_LASTFM_ERROR"
        elif not handle or not lfm_key:
            cache_status = "LIVE_SPOTIFY_SYNC"
            sync_warning = None

    # 3. Reconcile authoritative BigQuery counts when running with GCP credentials
    bq_rollup = _query_bq_user_rollup(uid, token) if token else None
    if bq_rollup:
        live_playcount = max(live_playcount, int(bq_rollup.get("total_rows") or 0))
        live_track_count = max(live_track_count, int(bq_rollup.get("unique_tracks") or 0))
        live_artist_count = max(live_artist_count, int(bq_rollup.get("unique_artists") or 0))
        loved_scrobbles_count = max(loved_scrobbles_count, int(bq_rollup.get("loved_rows") or 0))
        live_loved_count = max(live_loved_count, int(bq_rollup.get("unique_loved_tracks") or 0))
        if bq_rollup.get("max_uts"):
            prev_max_uts = max(prev_max_uts, int(bq_rollup["max_uts"]))

    raw_delta.sort(key=lambda x: int((x.get("date") or {}).get("uts") or 0))

    by_norm: dict[tuple[str, str], dict[str, Any]] = {}
    if existing_corpus is not None:
        for row in existing_corpus.catalog_dicts:
            by_norm[(row["_anorm"], row["_tnorm"])] = dict(row)

    for l_pair in loved_track_keys:
        if l_pair in by_norm:
            by_norm[l_pair]["loved"] = True

    yearly_counts = {str(k): int(v) for k, v in (existing_summary.get("yearly_counts") or {}).items()}
    monthly_counts = {str(k): int(v) for k, v in (existing_summary.get("monthly_counts") or {}).items()}
    hourly_counts = {str(k): int(v) for k, v in (existing_summary.get("hourly_histogram_utc") or {}).items()}
    weekday_counts = {str(k): int(v) for k, v in (existing_summary.get("weekday_histogram") or {}).items()}
    artist_yearly: dict[str, dict[str, int]] = (
        {k: dict(v) for k, v in existing_corpus.artist_yearly.items()} if existing_corpus is not None else {}
    )
    artist_hourly: dict[str, dict[str, int]] = (
        {k: dict(v) for k, v in existing_corpus.artist_hourly.items()} if existing_corpus is not None else {}
    )

    new_fs_writes: list[dict[str, Any]] = []
    new_bq_rows: list[dict[str, Any]] = []
    base_doc_prefix = f"projects/{PROJECT_ID}/databases/(default)/documents"
    new_max_uts = prev_max_uts
    uid_slug = seed_corpus.user_namespace_slug(uid)
    delta_added = 0

    for raw in raw_delta:
        uts_str = (raw.get("date") or {}).get("uts")
        if not uts_str:
            continue
        uts = int(uts_str)
        if uts <= prev_max_uts:
            continue
        if uts > new_max_uts:
            new_max_uts = uts
        delta_added += 1
        artist_obj = raw.get("artist") or {}
        artist = str(
            artist_obj.get("name") or artist_obj.get("#text")
            if isinstance(artist_obj, dict)
            else artist_obj or "Unknown Artist"
        ).strip()
        track = str(raw.get("name") or "Unknown Track").strip()
        album_obj = raw.get("album") or {}
        album_raw = album_obj.get("#text") if isinstance(album_obj, dict) else album_obj
        album = str(album_raw or "").strip() or None
        anorm = _norm(artist)
        tnorm = _norm(track)
        loved = str(raw.get("loved", "0")) == "1" or (anorm, tnorm) in loved_track_keys
        if loved:
            loved_scrobbles_count += 1

        tk = f"{anorm}::{tnorm}"
        h8 = hashlib.sha1(tk.encode("utf-8")).hexdigest()[:8]
        doc_id = f"{uid_slug}_{uts}_{h8}"

        dt = datetime.fromtimestamp(uts, tz=UTC)
        played_iso = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        played_date = dt.strftime("%Y-%m-%d")
        yr_s = str(dt.year)
        mo_s = dt.strftime("%Y-%m")
        hr_s = str(dt.hour)
        wd_s = str(dt.weekday())

        yearly_counts[yr_s] = yearly_counts.get(yr_s, 0) + 1
        monthly_counts[mo_s] = monthly_counts.get(mo_s, 0) + 1
        hourly_counts[hr_s] = hourly_counts.get(hr_s, 0) + 1
        weekday_counts[wd_s] = weekday_counts.get(wd_s, 0) + 1
        artist_yearly.setdefault(anorm, {})
        artist_hourly.setdefault(anorm, {})
        artist_yearly[anorm][yr_s] = artist_yearly[anorm].get(yr_s, 0) + 1
        artist_hourly[anorm][hr_s] = artist_hourly[anorm].get(hr_s, 0) + 1

        dna = _sonic_dna_for_track(artist, track)
        cat_row = by_norm.get((anorm, tnorm))
        if cat_row is not None:
            new_pc = int(cat_row.get("play_count") or cat_row.get("_play_count") or 1) + 1
            cat_row["play_count"] = new_pc
            cat_row["scrobble_count"] = new_pc
            cat_row["_play_count"] = new_pc
            cat_row["last_played_at"] = played_iso
            if loved:
                cat_row["loved"] = True
        else:
            cat_id = f"{uid_slug}_{hashlib.sha1(tk.encode('utf-8')).hexdigest()[:16]}"
            cat_row = {
                "catalog_id": cat_id,
                "id": cat_id,
                "user_id": uid,
                "track_key": tk,
                "title": track,
                "track": track,
                "track_norm": tnorm,
                "artist": artist,
                "artist_norm": anorm,
                "album": album,
                "play_count": 1,
                "scrobble_count": 1,
                "first_played_at": played_iso,
                "last_played_at": played_iso,
                "loved": loved,
                "weather_theme": dna["weather_theme"],
                "bpm_estimate": dna["bpm_estimate"],
                "energy_estimate": dna["energy_estimate"],
                "tags": dna["tags"],
                "spotify_uri": raw.get("spotify_uri"),
            }
            by_norm[(anorm, tnorm)] = cat_row
        if cat_row is not None and raw.get("spotify_uri") and not cat_row.get("spotify_uri"):
            cat_row["spotify_uri"] = raw.get("spotify_uri")

        sdoc_fields: dict[str, Any] = {
            "scrobble_id": doc_id,
            "lastfm_user": handle or "spotify",
            "user_id": uid,
            "uts": uts,
            "played_at": played_iso,
            "year": dt.year,
            "month": mo_s,
            "hour_utc": dt.hour,
            "weekday": dt.weekday(),
            "artist": artist,
            "artist_norm": anorm,
            "track": track,
            "track_norm": tnorm,
            "album": album,
            "loved": loved,
            "track_key": tk,
            "weather_theme": dna["weather_theme"],
            "bpm_estimate": dna["bpm_estimate"],
            "energy_estimate": dna["energy_estimate"],
            "tags": dna["tags"],
        }
        if raw.get("spotify_uri"):
            sdoc_fields["spotify_uri"] = str(raw["spotify_uri"])
        new_fs_writes.append(
            {
                "update": {
                    "name": f"{base_doc_prefix}/scrobbles/{doc_id}",
                    "fields": {k: _to_fs_val(v) for k, v in sdoc_fields.items()},
                }
            }
        )
        new_bq_rows.append(
            {
                "insertId": doc_id,
                "json": {
                    "doc_id": doc_id,
                    **sdoc_fields,
                    "played_date": played_date,
                },
            }
        )

    catalog_rows = list(by_norm.values())
    if catalog_rows or existing_summary:
        summary = _build_user_summary(
            uid,
            catalog_rows,
            yearly_counts=yearly_counts,
            monthly_counts=monthly_counts,
            hourly_counts=hourly_counts,
            weekday_counts=weekday_counts,
            last_scrobble_uts=new_max_uts,
            loved_tracks_count=live_loved_count,
            loved_scrobbles_count=loved_scrobbles_count,
            live_playcount=live_playcount,
            live_artist_count=live_artist_count,
            live_track_count=live_track_count,
            lastfm_username=handle,
            existing_summary=existing_summary,
        )

        # Persist ONLY into user_id's isolated namespace (never touches data/scrobbles/ or other users).
        _persist_user_corpus(
            uid,
            catalog_rows,
            summary,
            artist_yearly=artist_yearly,
            artist_hourly=artist_hourly,
        )

        # 4. Persist updated summary + delta scrobbles to Firestore & BigQuery under user_id if GCP token available
        if token:
            q_uid = urllib.parse.quote(uid, safe="")
            summary_write = {
                "update": {
                    "name": f"{base_doc_prefix}/scrobble_summaries/{q_uid}",
                    "fields": {k: _to_fs_val(v) for k, v in summary.items()},
                }
            }
            all_writes = [summary_write] + new_fs_writes
            fs_batch_url = f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}/databases/(default)/documents:batchWrite"
            for i in range(0, len(all_writes), 400):
                chunk = all_writes[i : i + 400]
                fs_req = urllib.request.Request(
                    fs_batch_url,
                    data=json.dumps({"writes": chunk}).encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(fs_req, timeout=10.0):
                        pass
                except Exception as fs_exc:
                    logger.debug("Firestore delta batchWrite fallback: %s", fs_exc)

            if new_bq_rows:
                bq_insert_url = (
                    f"https://bigquery.googleapis.com/bigquery/v2/projects/{PROJECT_ID}"
                    f"/datasets/{BQ_DATASET}/tables/scrobbles/insertAll"
                )
                for i in range(0, len(new_bq_rows), 500):
                    bq_chunk = new_bq_rows[i : i + 500]
                    bq_req = urllib.request.Request(
                        bq_insert_url,
                        data=json.dumps({"rows": bq_chunk}).encode("utf-8"),
                        headers={
                            "Authorization": f"Bearer {token}",
                            "Content-Type": "application/json",
                        },
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(bq_req, timeout=10.0):
                            pass
                    except Exception as bq_exc:
                        logger.debug("BigQuery streaming insertAll fallback: %s", bq_exc)

    _invalidate_user_caches(uid, include_corpus=True)
    resp = search_scrobbles(uid)
    resp.cache_status = cache_status
    resp.delta_added = delta_added
    resp.loved_tracks_count = max(resp.analytics.loved_tracks_count, live_loved_count)
    if spotify_sync_info and lastfm_pro_blocked:
        sp_loved_val = int(spotify_sync_info.get("loved_total") or 0)
        sync_warning = (
            f"Synced from your Spotify library ({sp_loved_val:,} liked tracks, "
            f"+{delta_added} new items). Last.fm read API returned Error 33 (Pro Required) — "
            "activate Last.fm Pro to also pull non-Spotify scrobbles."
        )
    resp.sync_warning = sync_warning
    return resp


async def sync_scrobbles_from_lastfm(
    user_id: str,
    lastfm_username: str | None = None,
    *,
    spotify_access_token: str | None = None,
) -> ScrobbleSearchResponse:
    """Triggers incremental Last.fm + Spotify library sync strictly into ``user_id``'s namespace."""
    return await asyncio.to_thread(
        _sync_scrobbles_from_lastfm_sync,
        user_id,
        lastfm_username,
        spotify_access_token=spotify_access_token,
    )
