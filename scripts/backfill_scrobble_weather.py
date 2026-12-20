"""Offline-testable Open-Meteo Historical Archive weather backfill for BaroGroove scrobbles.

Joins historical scrobble JSONL records against Open-Meteo Archive hourly weather
observations by UTC hour, attaching:
  - ``pressure_msl`` (mean sea-level barometric pressure, hPa)
  - ``pressure_trend_6h`` (6-hour pressure delta ``p(t) - p(t - 6h)``, hPa)
  - ``temperature_2m`` (2m air temperature, °C)
  - ``precipitation`` (hourly precipitation, mm)

Never writes into the read-only ``data/scrobbles/`` seed corpus; writes only to
explicit non-seed output paths or ``seed_corpus.RUNTIME_CACHE_DIR``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from backend.app.almanac import seed_corpus

logger = logging.getLogger(__name__)

OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
HOURLY_VARIABLES = ("pressure_msl", "temperature_2m", "precipitation")
DEFAULT_LAT = 50.8503  # Brussels
DEFAULT_LON = 4.3517

FetcherFn = Callable[[str], dict[str, Any]]


def parse_scrobble_utc_hour(record: dict[str, Any]) -> datetime | None:
    """Extract a scrobble's UTC timestamp truncated to the top of the hour."""
    uts = record.get("uts")
    if uts is not None and not isinstance(uts, bool):
        try:
            dt = datetime.fromtimestamp(int(uts), tz=UTC)
            return dt.replace(minute=0, second=0, microsecond=0)
        except (TypeError, ValueError, OSError):
            pass

    for field in ("played_at", "last_played_at", "timestamp"):
        raw = record.get(field)
        if not raw:
            continue
        if isinstance(raw, datetime):
            dt = raw.astimezone(UTC) if raw.tzinfo else raw.replace(tzinfo=UTC)
            return dt.replace(minute=0, second=0, microsecond=0)
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                continue
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            try:
                dt = datetime.fromisoformat(text)
                dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
                return dt.replace(minute=0, second=0, microsecond=0)
            except ValueError:
                continue
    return None


def _hour_key(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:00")


def _parse_hour_key(raw: str) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
        return dt.replace(minute=0, second=0, microsecond=0)
    except ValueError:
        return None


def _opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def index_open_meteo_hourly(payload: dict[str, Any]) -> dict[str, dict[str, float | None]]:
    """Index an Open-Meteo Archive JSON payload by UTC hour key ``YYYY-MM-DDTHH:00``.

    Computes ``pressure_trend_6h`` as ``pressure_msl(t) - pressure_msl(t - 6h)``
    whenever both hourly readings exist.
    """
    hourly = payload.get("hourly") if isinstance(payload, dict) else None
    if not isinstance(hourly, dict):
        return {}

    times = hourly.get("time") or []
    pressures = hourly.get("pressure_msl") or []
    temps = hourly.get("temperature_2m") or []
    precips = hourly.get("precipitation") or []

    parsed_pressure_by_dt: dict[datetime, float] = {}
    raw_entries: list[tuple[datetime, str, float | None, float | None, float | None]] = []

    for idx, t_raw in enumerate(times):
        dt = _parse_hour_key(str(t_raw))
        if dt is None:
            continue
        key = _hour_key(dt)
        p_val = _opt_float(pressures[idx]) if idx < len(pressures) else None
        temp_val = _opt_float(temps[idx]) if idx < len(temps) else None
        prec_val = _opt_float(precips[idx]) if idx < len(precips) else None
        if p_val is not None:
            parsed_pressure_by_dt[dt] = p_val
        raw_entries.append((dt, key, p_val, temp_val, prec_val))

    index: dict[str, dict[str, float | None]] = {}
    for dt, key, p_val, temp_val, prec_val in raw_entries:
        trend_6h: float | None = None
        if p_val is not None:
            prev_p = parsed_pressure_by_dt.get(dt - timedelta(hours=6))
            if prev_p is not None:
                trend_6h = round(p_val - prev_p, 2)
        index[key] = {
            "pressure_msl": round(p_val, 2) if p_val is not None else None,
            "pressure_trend_6h": trend_6h,
            "temperature_2m": round(temp_val, 2) if temp_val is not None else None,
            "precipitation": round(prec_val, 2) if prec_val is not None else None,
        }
    return index


def build_archive_url(lat: float, lon: float, start_date: str, end_date: str) -> str:
    """Build a canonical Open-Meteo Historical Archive query URL (UTC)."""
    params = urllib.parse.urlencode(
        {
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "start_date": start_date,
            "end_date": end_date,
            "hourly": ",".join(HOURLY_VARIABLES),
            "timezone": "UTC",
        }
    )
    return f"{OPEN_METEO_ARCHIVE_URL}?{params}"


def _default_http_fetch(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "BaroGroove-WeatherBackfill/1.0"})
    with urllib.request.urlopen(req, timeout=20.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_open_meteo_archive(
    lat: float,
    lon: float,
    start_date: str,
    end_date: str,
    *,
    fetcher: FetcherFn | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Fetch an Open-Meteo Historical Archive window, with optional disk caching and offline injection."""
    url = build_archive_url(lat, lon, start_date, end_date)
    cache_file: Path | None = None
    if cache_dir is not None:
        if seed_corpus.is_seed_path(cache_dir):
            raise seed_corpus.SeedCorpusWriteRefused(
                f"Refusing to cache Open-Meteo archive inside read-only seed corpus: {cache_dir}"
            )
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        cache_file = cache_dir / f"open_meteo_{start_date}_{end_date}_{digest}.json"
        if cache_file.is_file():
            return json.loads(cache_file.read_text(encoding="utf-8"))

    if fetcher is None and os.environ.get("BG_WEATHER_OFFLINE") == "1":
        raise RuntimeError(
            "Open-Meteo Historical Archive fetch blocked in BG_WEATHER_OFFLINE=1 mode "
            "without a cached archive file or injected fetcher."
        )

    fetch_fn = fetcher or _default_http_fetch
    payload = fetch_fn(url)
    if cache_file is not None:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(payload), encoding="utf-8")
    return payload


def join_scrobbles_with_weather(
    records: Iterable[dict[str, Any]],
    hourly_index: dict[str, dict[str, float | None]],
    *,
    lat: float = DEFAULT_LAT,
    lon: float = DEFAULT_LON,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Join scrobble dicts with indexed Open-Meteo hourly weather by UTC hour.

    Returns ``(enriched_records, stats)`` without mutating input dicts in place.
    """
    enriched: list[dict[str, Any]] = []
    total = 0
    matched = 0
    unmatched = 0

    for rec in records:
        total += 1
        out = dict(rec)
        dt = parse_scrobble_utc_hour(rec)
        wx = hourly_index.get(_hour_key(dt)) if dt is not None else None
        if wx is not None and wx.get("pressure_msl") is not None:
            out["pressure_msl"] = wx["pressure_msl"]
            out["pressure_trend_6h"] = wx["pressure_trend_6h"]
            out["temperature_2m"] = wx["temperature_2m"]
            out["precipitation"] = wx["precipitation"]
            out["weather_lat"] = round(float(lat), 4)
            out["weather_lon"] = round(float(lon), 4)
            matched += 1
        else:
            unmatched += 1
        enriched.append(out)

    return enriched, {"total": total, "matched": matched, "unmatched": unmatched}


def _date_chunks(start: date, end: date, chunk_days: int = 365) -> list[tuple[str, str]]:
    chunks: list[tuple[str, str]] = []
    cur = start
    step = max(1, int(chunk_days))
    while cur <= end:
        nxt = min(end, cur + timedelta(days=step - 1))
        chunks.append((cur.isoformat(), nxt.isoformat()))
        cur = nxt + timedelta(days=1)
    return chunks


def backfill_jsonl_file(
    input_path: Path,
    output_path: Path,
    *,
    lat: float = DEFAULT_LAT,
    lon: float = DEFAULT_LON,
    fetcher: FetcherFn | None = None,
    cache_dir: Path | None = None,
    chunk_days: int = 365,
) -> dict[str, int]:
    """Read scrobble JSONL, join with Open-Meteo Archive weather, and write enriched JSONL.

    Refuses to write inside the read-only ``data/scrobbles/`` seed corpus.
    """
    if seed_corpus.is_seed_path(output_path):
        raise seed_corpus.SeedCorpusWriteRefused(
            f"Refusing to write weather backfill into read-only seed corpus: {output_path}"
        )

    records: list[dict[str, Any]] = []
    hours: list[datetime] = []
    with input_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            rec = json.loads(line)
            records.append(rec)
            dt = parse_scrobble_utc_hour(rec)
            if dt is not None:
                hours.append(dt)

    hourly_index: dict[str, dict[str, float | None]] = {}
    if hours:
        # Pad start by 1 day so the first 6 hours can compute pressure_trend_6h.
        min_date = (min(hours) - timedelta(days=1)).date()
        max_date = max(hours).date()
        for s_str, e_str in _date_chunks(min_date, max_date, chunk_days=chunk_days):
            payload = fetch_open_meteo_archive(
                lat,
                lon,
                s_str,
                e_str,
                fetcher=fetcher,
                cache_dir=cache_dir,
            )
            hourly_index.update(index_open_meteo_hourly(payload))

    enriched, stats = join_scrobbles_with_weather(records, hourly_index, lat=lat, lon=lon)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        for row in enriched:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backfill historical BaroGroove scrobbles with Open-Meteo Archive hourly weather."
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=seed_corpus.SEED_CORPUS_DIR / "track_catalog.jsonl",
        help="Input JSONL file of scrobbles or catalog entries (read-only).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=seed_corpus.RUNTIME_CACHE_DIR / "scrobbles_weather.jsonl",
        help="Output JSONL path (must be outside data/scrobbles/).",
    )
    parser.add_argument(
        "--lat", type=float, default=DEFAULT_LAT, help="Latitude (default: Brussels 50.8503)."
    )
    parser.add_argument(
        "--lon", type=float, default=DEFAULT_LON, help="Longitude (default: Brussels 4.3517)."
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=seed_corpus.RUNTIME_CACHE_DIR / "open_meteo_archive",
        help="Optional directory to cache Open-Meteo archive responses.",
    )
    args = parser.parse_args(argv)
    stats = backfill_jsonl_file(
        args.input,
        args.output,
        lat=args.lat,
        lon=args.lon,
        cache_dir=args.cache_dir,
    )
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
