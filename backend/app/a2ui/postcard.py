"""Zero-dependency, XSS-escaped 1200x630 SVG Barograph Postcard generator.

Renders a shareable OpenGraph-ratio (1200x630) SVG card in BAROGROOVE's high-contrast
executive house style:
  * Theme palette gradient backdrop & framing
  * 2-line rationale headline with gold restraint rule
  * 6-hour barometric pressure sparkline
  * Playlist arc silhouette with peak marker
  * Hero BPM readout & 7-dimension SonicVector meters

All dynamic strings are strictly escaped with :func:`html.escape` (``quote=True``)
and every colour token is validated against ``#RRGGBB`` before interpolation so
untrusted playlist titles, locations, or headlines can never inject markup.
"""

from __future__ import annotations

import hashlib
import html
import math
import textwrap
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from ..contracts import SONIC_DIMS, Playlist, SkyVector, SonicVector, clamp, resolve_theme_id
from ..forge.arc import ArcShape, choose_shape, peak_shift_for, sample_curve
from ..sky.extract import summarise
from ..sonic.corridors import get_corridor
from ..sonic.rationale import PRESSURE_TREND_KNEE_HPA, build_rationale
from ..sonic.themes import THEMES, suggest_theme
from .palette import BASE, THEME_PALETTES, is_hex

__all__ = [
    "POSTCARD_WIDTH",
    "POSTCARD_HEIGHT",
    "POSTCARD_CACHE_MAXSIZE",
    "POSTCARD_CACHE_TTL_S",
    "CachedPostcard",
    "PostcardCache",
    "compute_postcard_etag",
    "etag_matches",
    "get_public_postcard_cache",
    "clear_public_postcard_cache",
    "render_postcard_svg",
    "render_playlist_postcard_svg",
    "render_public_playlist_postcard",
]

POSTCARD_WIDTH: Final[int] = 1200
POSTCARD_HEIGHT: Final[int] = 630
POSTCARD_CACHE_MAXSIZE: Final[int] = 128
POSTCARD_CACHE_TTL_S: Final[float] = 3600.0

_SONIC_LABELS: Final[dict[str, str]] = {
    "valence": "Valence",
    "energy": "Energy",
    "tempo": "Tempo",
    "acousticness": "Acoustic",
    "density": "Density",
    "grit": "Grit",
    "spatiality": "Reverb",
}


def _esc(value: object) -> str:
    """Strictly XML/HTML-escape any dynamic text for SVG text nodes and attributes."""
    text = "" if value is None else str(value)
    # Strip control characters except tab/newline/CR, then collapse whitespace.
    cleaned = "".join(ch if (ord(ch) >= 32 or ch in "\t\n\r") else " " for ch in text)
    cleaned = " ".join(cleaned.split())
    return html.escape(cleaned, quote=True)


def _safe_hex(value: str | None, fallback: str) -> str:
    if value and is_hex(value):
        return value
    return fallback


def _finite(value: float, default: float = 0.0) -> float:
    return float(value) if math.isfinite(value) else default


def _wrap_two_lines(text: str, width: int = 54) -> tuple[str, str]:
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return ("Pressure holding steady.", "")
    wrapped = textwrap.wrap(cleaned, width=width)
    if len(wrapped) == 1:
        return (wrapped[0], "")
    line1 = wrapped[0]
    if len(wrapped) == 2:
        return (line1, wrapped[1])
    line2 = wrapped[1]
    if len(line2) > width - 1:
        line2 = line2[: max(1, width - 1)].rstrip()
    return (line1, f"{line2}...")


def _pressure_points(sky: SkyVector, pressure_series: Sequence[float] | None) -> tuple[list[float], float]:
    """Return a clean >=2-point pressure series (hPa) and its 6h delta."""
    if pressure_series:
        clean = [float(p) for p in pressure_series if isinstance(p, (int, float)) and math.isfinite(float(p))]
        if len(clean) >= 2:
            return clean[-24:], round(clean[-1] - clean[0], 1)

    bounded = clamp(_finite(sky.pressure_trend_6h), -0.99, 0.99)
    delta_hpa = math.atanh(bounded) * PRESSURE_TREND_KNEE_HPA
    p_now = 1013.2 + _finite(sky.pressure_norm_deviation) * 12.0
    p_start = p_now - delta_hpa
    # Synthesise a smooth 7-point 6h curve (t = -6h .. 0h) with a gentle synoptic ease.
    points: list[float] = []
    for i in range(7):
        frac = i / 6.0
        eased = frac * frac * (3.0 - 2.0 * frac)
        points.append(round(p_start + delta_hpa * eased, 2))
    return points, round(delta_hpa, 1)


def _polyline_coords(
    values: Sequence[float],
    *,
    x: float,
    y: float,
    w: float,
    h: float,
    y_min: float | None = None,
    y_max: float | None = None,
) -> list[tuple[float, float]]:
    if not values:
        return []
    n = len(values)
    lo = min(values) if y_min is None else y_min
    hi = max(values) if y_max is None else y_max
    span = hi - lo
    if span < 1e-6:
        lo -= 1.0
        hi += 1.0
        span = 2.0

    coords: list[tuple[float, float]] = []
    for idx, val in enumerate(values):
        fx = 0.0 if n == 1 else idx / (n - 1)
        fy = clamp((val - lo) / span, 0.0, 1.0)
        px = x + fx * w
        py = y + (1.0 - fy) * h
        coords.append((px, py))
    return coords


def render_postcard_svg(
    *,
    sky: SkyVector,
    sonic: SonicVector,
    theme_id: str | None = None,
    genre_id: str | None = None,
    title: str | None = None,
    headline: str | None = None,
    location_label: str | None = None,
    arc_shape: ArcShape | None = None,
    pressure_series: Sequence[float] | None = None,
    sky_summary: str | None = None,
) -> str:
    """Render a zero-dependency, XSS-escaped 1200x630 SVG Barograph Postcard."""
    canonical_theme = resolve_theme_id(theme_id) if theme_id else None
    if not canonical_theme or canonical_theme not in THEMES:
        suggested, _ = suggest_theme(sky)
        canonical_theme = suggested.id
    theme = THEMES[canonical_theme]
    corridor = get_corridor(genre_id)

    raw_pal = THEME_PALETTES.get(canonical_theme, BASE)
    c_canvas = _safe_hex(raw_pal.get("canvas"), BASE["canvas"])
    c_surface = _safe_hex(raw_pal.get("surface"), BASE["surface"])
    c_sunken = _safe_hex(raw_pal.get("surfaceSunken"), BASE["surfaceSunken"])
    c_border = _safe_hex(raw_pal.get("border"), BASE["border"])
    c_ink = _safe_hex(raw_pal.get("ink"), BASE["ink"])
    c_muted = _safe_hex(raw_pal.get("inkMuted"), BASE["inkMuted"])
    c_accent = _safe_hex(raw_pal.get("accent"), BASE["accent"])
    c_accent_soft = _safe_hex(raw_pal.get("accentSoft"), BASE["accentSoft"])
    c_accent_ink = _safe_hex(raw_pal.get("accentInk"), BASE["accentInk"])
    c_gold = _safe_hex(raw_pal.get("gold"), BASE["gold"])
    c_gold_soft = _safe_hex(raw_pal.get("goldSoft"), BASE["goldSoft"])
    c_gold_ink = _safe_hex(raw_pal.get("goldInk"), BASE["goldInk"])

    shape = arc_shape
    if shape is None:
        shape, _ = choose_shape(sky)
    curve = sample_curve(shape, 18, peak_shift=peak_shift_for(sky, shape))

    if headline is None or not str(headline).strip():
        rat = build_rationale(sky=sky, sonic=sonic, theme=theme, corridor=corridor)
        headline_text = rat.headline
    else:
        headline_text = str(headline)

    line1, line2 = _wrap_two_lines(headline_text, width=56)
    card_title = title.strip() if isinstance(title, str) and title.strip() else f"{theme.name} Barograph"
    loc = (
        location_label.strip()
        if isinstance(location_label, str) and location_label.strip()
        else (sky.coordinates.label if sky.coordinates and sky.coordinates.label else "Atmospheric Lab")
    )
    summary_text = (
        sky_summary.strip() if isinstance(sky_summary, str) and sky_summary.strip() else summarise(sky)
    )
    bpm = round(_finite(sonic.tempo_bpm, 108.0))

    # 1. 6h Pressure Sparkline geometry (left panel: x=48..396, y=288..532)
    p_vals, p_delta = _pressure_points(sky, pressure_series)
    p_min, p_max = min(p_vals), max(p_vals)
    p_pad = max(1.0, (p_max - p_min) * 0.18)
    p_coords = _polyline_coords(
        p_vals,
        x=72.0,
        y=360.0,
        w=300.0,
        h=126.0,
        y_min=p_min - p_pad,
        y_max=p_max + p_pad,
    )
    p_points_attr = " ".join(f"{px:.1f},{py:.1f}" for px, py in p_coords)
    p_area_path = (
        f"M {p_coords[0][0]:.1f},486.0 "
        + " ".join(f"L {px:.1f},{py:.1f}" for px, py in p_coords)
        + f" L {p_coords[-1][0]:.1f},486.0 Z"
        if p_coords
        else ""
    )
    p_delta_label = f"{p_delta:+.1f} hPa / 6h"
    p_end_x, p_end_y = p_coords[-1] if p_coords else (372.0, 423.0)

    # 2. Arc Silhouette geometry (middle panel: x=420..768, y=288..532)
    arc_coords = _polyline_coords(
        curve,
        x=444.0,
        y=360.0,
        w=300.0,
        h=126.0,
        y_min=0.0,
        y_max=1.0,
    )
    arc_points_attr = " ".join(f"{ax:.1f},{ay:.1f}" for ax, ay in arc_coords)
    arc_area_path = (
        f"M {arc_coords[0][0]:.1f},486.0 "
        + " ".join(f"L {ax:.1f},{ay:.1f}" for ax, ay in arc_coords)
        + f" L {arc_coords[-1][0]:.1f},486.0 Z"
        if arc_coords
        else ""
    )
    peak_idx = max(range(len(curve)), key=lambda idx: curve[idx]) if curve else 0
    peak_x, peak_y = arc_coords[peak_idx] if arc_coords else (594.0, 390.0)

    # 3. 7-dim SonicVector meters (right panel: x=792..1152, y=288..532)
    sonic_map = sonic.as_dict()
    meter_rows: list[str] = []
    bar_x = 900.0
    bar_w = 184.0
    for idx, dim in enumerate(SONIC_DIMS):
        val = clamp(_finite(sonic_map.get(dim, 0.5), 0.5), 0.0, 1.0)
        row_y = 342.0 + idx * 25.0
        fill_w = max(4.0, val * bar_w)
        bar_color = c_gold if dim == "tempo" else c_accent
        meter_rows.append(
            f'    <text x="814" y="{row_y + 11:.1f}" font-size="12" font-weight="600" fill="{c_muted}">'
            f"{_esc(_SONIC_LABELS[dim])}</text>\n"
            f'    <rect x="{bar_x:.1f}" y="{row_y:.1f}" width="{bar_w:.1f}" height="12" rx="6" fill="{c_sunken}" />\n'
            f'    <rect x="{bar_x:.1f}" y="{row_y:.1f}" width="{fill_w:.1f}" height="12" rx="6" fill="{bar_color}" />\n'
            f'    <text x="1132" y="{row_y + 11:.1f}" text-anchor="end" font-size="12" font-weight="600" '
            f'font-family="ui-monospace, SFMono-Regular, Menlo, monospace" fill="{c_ink}">{val:.2f}</text>'
        )
    meters_svg = "\n".join(meter_rows)

    corridor_badge = f" · {corridor.name}" if corridor.id != "any" else ""
    theme_badge_text = f"{theme.name}{corridor_badge}"

    line2_svg = (
        f'  <text x="72" y="226" font-size="25" font-weight="650" fill="{c_ink}">{_esc(line2)}</text>\n'
        if line2
        else ""
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{POSTCARD_WIDTH}" height="{POSTCARD_HEIGHT}" '
        f'viewBox="0 0 {POSTCARD_WIDTH} {POSTCARD_HEIGHT}" role="img" '
        f'aria-label="BaroGroove Barograph Postcard: {_esc(card_title)}">\n'
        f"  <title>{_esc(card_title)} — BAROGROOVE</title>\n"
        f"  <defs>\n"
        f'    <linearGradient id="bg-grad" x1="0%" y1="0%" x2="100%" y2="100%">\n'
        f'      <stop offset="0%" stop-color="{c_canvas}" />\n'
        f'      <stop offset="60%" stop-color="{c_sunken}" />\n'
        f'      <stop offset="100%" stop-color="{c_accent_soft}" />\n'
        f"    </linearGradient>\n"
        f'    <linearGradient id="spark-fill" x1="0%" y1="0%" x2="0%" y2="100%">\n'
        f'      <stop offset="0%" stop-color="{c_accent}" stop-opacity="0.28" />\n'
        f'      <stop offset="100%" stop-color="{c_accent}" stop-opacity="0.02" />\n'
        f"    </linearGradient>\n"
        f'    <linearGradient id="arc-fill" x1="0%" y1="0%" x2="0%" y2="100%">\n'
        f'      <stop offset="0%" stop-color="{c_gold}" stop-opacity="0.30" />\n'
        f'      <stop offset="100%" stop-color="{c_gold}" stop-opacity="0.03" />\n'
        f"    </linearGradient>\n"
        f"  </defs>\n"
        f"\n"
        f'  <g font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif">\n'
        f'    <rect x="0" y="0" width="{POSTCARD_WIDTH}" height="{POSTCARD_HEIGHT}" fill="url(#bg-grad)" />\n'
        f'    <rect x="0" y="0" width="{POSTCARD_WIDTH}" height="8" fill="{c_accent}" />\n'
        f'    <rect x="24" y="24" width="1152" height="582" rx="16" fill="{c_surface}" '
        f'fill-opacity="0.92" stroke="{c_border}" stroke-width="1.5" />\n'
        f"\n"
        f"    <!-- Header -->\n"
        f'    <text x="56" y="72" font-size="14" font-weight="700" letter-spacing="2.2" fill="{c_accent}">'
        f"BAROGROOVE · BAROGRAPH POSTCARD</text>\n"
        f'    <text x="56" y="102" font-size="15" font-weight="600" fill="{c_muted}">'
        f"{_esc(card_title)} · {_esc(loc)}</text>\n"
        f"\n"
        f"    <!-- Theme & BPM badges -->\n"
        f'    <rect x="740" y="48" width="236" height="44" rx="22" fill="{c_accent_soft}" stroke="{c_border}" />\n'
        f'    <text x="858" y="75" text-anchor="middle" font-size="14" font-weight="700" fill="{c_accent_ink}">'
        f"{_esc(theme_badge_text)}</text>\n"
        f'    <rect x="992" y="44" width="152" height="52" rx="12" fill="{c_gold_soft}" stroke="{c_gold}" '
        f'stroke-width="1.2" />\n'
        f'    <text x="1068" y="78" text-anchor="middle" font-size="24" font-weight="750" '
        f'font-family="ui-monospace, SFMono-Regular, Menlo, monospace" fill="{c_gold_ink}">{bpm} BPM</text>\n'
        f"\n"
        f"    <!-- 2-line Rationale Headline -->\n"
        f'    <rect x="56" y="152" width="5" height="84" rx="2.5" fill="{c_gold}" />\n'
        f'    <text x="72" y="186" font-size="25" font-weight="650" fill="{c_ink}">{_esc(line1)}</text>\n'
        f"{line2_svg}"
        f"\n"
        f"    <!-- Panel 1: 6h Pressure Sparkline -->\n"
        f'    <rect x="48" y="276" width="348" height="260" rx="12" fill="{c_surface}" stroke="{c_border}" />\n'
        f'    <text x="72" y="308" font-size="11" font-weight="700" letter-spacing="1.4" fill="{c_muted}">'
        f"6H BAROGRAPH</text>\n"
        f'    <text x="372" y="308" text-anchor="end" font-size="13" font-weight="700" '
        f'font-family="ui-monospace, SFMono-Regular, Menlo, monospace" fill="{c_accent}">'
        f"{_esc(p_delta_label)}</text>\n"
        f'    <line x1="72" y1="360" x2="372" y2="360" stroke="{c_sunken}" stroke-width="1" />\n'
        f'    <line x1="72" y1="423" x2="372" y2="423" stroke="{c_sunken}" stroke-width="1" stroke-dasharray="4 4" />\n'
        f'    <line x1="72" y1="486" x2="372" y2="486" stroke="{c_border}" stroke-width="1" />\n'
        f'    <path d="{p_area_path}" fill="url(#spark-fill)" />\n'
        f'    <polyline points="{p_points_attr}" fill="none" stroke="{c_accent}" stroke-width="3" '
        f'stroke-linecap="round" stroke-linejoin="round" />\n'
        f'    <circle cx="{p_end_x:.1f}" cy="{p_end_y:.1f}" r="5" fill="{c_accent}" />\n'
        f'    <text x="72" y="514" font-size="11" fill="{c_muted}">-6h ({p_vals[0]:.1f} hPa)</text>\n'
        f'    <text x="372" y="514" text-anchor="end" font-size="11" fill="{c_muted}">'
        f"now ({p_vals[-1]:.1f} hPa)</text>\n"
        f"\n"
        f"    <!-- Panel 2: Arc Silhouette -->\n"
        f'    <rect x="420" y="276" width="348" height="260" rx="12" fill="{c_surface}" stroke="{c_border}" />\n'
        f'    <text x="444" y="308" font-size="11" font-weight="700" letter-spacing="1.4" fill="{c_muted}">'
        f"ARC SILHOUETTE</text>\n"
        f'    <text x="744" y="308" text-anchor="end" font-size="13" font-weight="700" fill="{c_gold_ink}">'
        f"{_esc(shape.name)}</text>\n"
        f'    <line x1="444" y1="486" x2="744" y2="486" stroke="{c_border}" stroke-width="1" />\n'
        f'    <path d="{arc_area_path}" fill="url(#arc-fill)" />\n'
        f'    <polyline points="{arc_points_attr}" fill="none" stroke="{c_gold}" stroke-width="3" '
        f'stroke-linecap="round" stroke-linejoin="round" />\n'
        f'    <circle cx="{peak_x:.1f}" cy="{peak_y:.1f}" r="5.5" fill="{c_gold}" />\n'
        f'    <text x="444" y="514" font-size="11" fill="{c_muted}">{_esc(shape.description)}</text>\n'
        f"\n"
        f"    <!-- Panel 3: Sonic Meters -->\n"
        f'    <rect x="792" y="276" width="360" height="260" rx="12" fill="{c_surface}" stroke="{c_border}" />\n'
        f'    <text x="814" y="308" font-size="11" font-weight="700" letter-spacing="1.4" fill="{c_muted}">'
        f"SONIC TARGET METERS</text>\n"
        f'    <text x="1132" y="308" text-anchor="end" font-size="12" font-weight="700" fill="{c_accent}">'
        f"{bpm} BPM</text>\n"
        f"{meters_svg}\n"
        f"\n"
        f"    <!-- Footer -->\n"
        f'    <text x="56" y="578" font-size="12" font-weight="600" fill="{c_muted}">'
        f"{_esc(summary_text)}</text>\n"
        f'    <text x="1144" y="578" text-anchor="end" font-size="12" font-weight="700" fill="{c_accent}">'
        f"bg.netdev.be · Creative Atmospheric Lab</text>\n"
        f"  </g>\n"
        f"</svg>\n"
    )


def render_playlist_postcard_svg(
    playlist: Playlist,
    *,
    pressure_series: Sequence[float] | None = None,
) -> str:
    """Render a 1200x630 SVG Barograph Postcard directly from a forged :class:`Playlist`."""
    location = (
        playlist.coordinates.label
        if playlist.coordinates and playlist.coordinates.label
        else (playlist.sky.coordinates.label if playlist.sky.coordinates else None)
    )
    return render_postcard_svg(
        sky=playlist.sky,
        sonic=playlist.sonic_target,
        theme_id=playlist.theme_id,
        genre_id=playlist.genre_id,
        title=playlist.title,
        headline=playlist.rationale.headline if playlist.rationale else None,
        location_label=location,
        pressure_series=pressure_series,
    )


# ---------------------------------------------------------------------------
# Bounded LRU + TTL cache and ETag helpers for public Barograph Postcards
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CachedPostcard:
    """Cached SVG Barograph Postcard along with its strong ETag and expiry."""

    svg: str
    etag: str
    expires_at: float


def compute_postcard_etag(payload: str | bytes) -> str:
    """Return a strong quoted SHA-256 ETag for an SVG or HTML payload."""
    raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    digest = hashlib.sha256(raw).hexdigest()[:32]
    return f'"{digest}"'


def _normalize_etag(tag: str) -> str:
    cleaned = tag.strip()
    if cleaned.startswith(("W/", "w/")):
        cleaned = cleaned[2:].strip()
    return cleaned


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Evaluate an HTTP ``If-None-Match`` header against ``etag`` (RFC 9110 §13.1.2)."""
    if not if_none_match or not etag:
        return False
    target = _normalize_etag(etag)
    for part in if_none_match.split(","):
        token = part.strip()
        if not token:
            continue
        if token == "*":
            return True
        if _normalize_etag(token) == target:
            return True
    return False


class PostcardCache:
    """Thread-safe bounded LRU + TTL cache (<= 128 cards, 1h TTL by default)."""

    def __init__(
        self,
        *,
        maxsize: int = POSTCARD_CACHE_MAXSIZE,
        ttl_seconds: float = POSTCARD_CACHE_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._maxsize: int = max(1, min(int(maxsize), POSTCARD_CACHE_MAXSIZE))
        self._ttl_seconds: float = max(0.0, float(ttl_seconds))
        self._clock: Callable[[], float] = clock
        self._entries: OrderedDict[str, CachedPostcard] = OrderedDict()
        self._lock = threading.RLock()

    @property
    def maxsize(self) -> int:
        return self._maxsize

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    def _evict_expired_locked(self, now: float) -> None:
        expired = [k for k, entry in self._entries.items() if now >= entry.expires_at]
        for k in expired:
            self._entries.pop(k, None)

    def get(self, key: str) -> CachedPostcard | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if self._clock() >= entry.expires_at:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return entry

    def set(self, key: str, svg: str, *, etag: str | None = None) -> CachedPostcard:
        now = self._clock()
        entry = CachedPostcard(
            svg=svg,
            etag=etag if etag is not None else compute_postcard_etag(svg),
            expires_at=now + self._ttl_seconds,
        )
        with self._lock:
            self._evict_expired_locked(now)
            if key in self._entries:
                self._entries.move_to_end(key)
            else:
                while len(self._entries) >= self._maxsize:
                    self._entries.popitem(last=False)
            self._entries[key] = entry
        return entry

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            self._evict_expired_locked(self._clock())
            return len(self._entries)


_PUBLIC_POSTCARD_CACHE = PostcardCache(
    maxsize=POSTCARD_CACHE_MAXSIZE,
    ttl_seconds=POSTCARD_CACHE_TTL_S,
)


def get_public_postcard_cache() -> PostcardCache:
    """Return the process-wide bounded LRU+TTL cache for public postcards."""
    return _PUBLIC_POSTCARD_CACHE


def clear_public_postcard_cache() -> None:
    """Clear the process-wide public postcard cache (useful in tests)."""
    _PUBLIC_POSTCARD_CACHE.clear()


def _public_postcard_cache_key(
    playlist: Playlist,
    pressure_series: Sequence[float] | None = None,
) -> str:
    if not pressure_series:
        return str(playlist.id)
    series_sig = hashlib.sha256(
        ",".join(f"{float(v):.2f}" for v in pressure_series if math.isfinite(float(v))).encode("utf-8")
    ).hexdigest()[:12]
    return f"{playlist.id}:{series_sig}"


def render_public_playlist_postcard(
    playlist: Playlist,
    *,
    pressure_series: Sequence[float] | None = None,
    cache: PostcardCache | None = None,
) -> CachedPostcard:
    """Render (or fetch from bounded LRU+TTL cache) a public playlist postcard + ETag."""
    store = cache if cache is not None else _PUBLIC_POSTCARD_CACHE
    key = _public_postcard_cache_key(playlist, pressure_series)
    cached = store.get(key)
    if cached is not None:
        return cached
    svg = render_playlist_postcard_svg(playlist, pressure_series=pressure_series)
    return store.set(key, svg)
