"""Offline-first historical weather join runner & empirical Pressure Sensitivity report CLI.

Pairs ``scripts/backfill_scrobble_weather.py`` (Open-Meteo Historical Archive hourly
weather joiner) with ``backend/app/dataviz/pressure_report.py`` to compute bucketed
sonic deltas, measured Pressure Sensitivity Index (PSI), and seasonal / time-of-day
stratification.

Safety & Hermeticity
--------------------
- Never writes into the read-only ``data/scrobbles/`` seed corpus; every output and
  cache target is guarded by ``seed_corpus.refuse_if_seed``.
- Default outputs land strictly under ``.cache/scrobbles/pressure_report/``.
- ``--fixture`` runs a deterministic, zero-network end-to-end join + analytics pipeline.
- ``--dry-run`` computes the report in memory without writing any files to disk.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from backend.app.almanac import seed_corpus
from backend.app.dataviz.pressure_report import (
    DEFAULT_MIN_SAMPLE_SIZE,
    PressureSensitivityReport,
    build_pressure_sensitivity_report,
    render_markdown_summary,
)
from scripts import backfill_scrobble_weather as backfill

DEFAULT_OUTPUT_DIR: Path = seed_corpus.RUNTIME_CACHE_DIR / "pressure_report"
DEFAULT_JOINED_OUTPUT: Path = seed_corpus.RUNTIME_CACHE_DIR / "scrobbles_weather.jsonl"
DEFAULT_ARCHIVE_CACHE_DIR: Path = seed_corpus.RUNTIME_CACHE_DIR / "open_meteo_archive"
FIXTURE_GENERATED_AT: str = "2026-01-15T00:00:00Z"


def build_deterministic_fixture() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Construct a deterministic offline fixture corpus and matching Open-Meteo archive payload.

    Spans winter (January) and summer (July), morning (08:00 UTC) and dusk (19:00 UTC),
    across falling (<-4 hPa/6h), steady (-4..+4 hPa/6h), and rising (>+4 hPa/6h) regimes.
    """
    times: list[str] = []
    pressures: list[float] = []
    temps: list[float] = []
    precips: list[float] = []
    scrobbles: list[dict[str, Any]] = []

    # 36 days across winter (Jan 2025) and summer (Jul 2025) -> 72 deterministic scrobbles
    # (12 per regime x 3 regimes x 2 seasons, split evenly across morning & dusk).
    day_configs: list[tuple[datetime, str, float, float]] = []
    winter_start = datetime(2025, 1, 5, 0, 0, tzinfo=UTC)
    summer_start = datetime(2025, 7, 5, 0, 0, tzinfo=UTC)
    regimes: tuple[tuple[str, float, float], ...] = (
        ("falling", 1004.0, -6.0),
        ("steady", 1014.0, 0.5),
        ("rising", 1024.0, 6.0),
    )

    for idx in range(18):
        regime_name, base_p, trend_6h = regimes[idx % 3]
        day_configs.append((winter_start + timedelta(days=idx), regime_name, base_p, trend_6h))
        day_configs.append((summer_start + timedelta(days=idx), regime_name, base_p + 2.0, trend_6h))

    day_configs.sort(key=lambda item: item[0])

    track_catalog: dict[str, tuple[str, str, str]] = {
        "falling": ("Portishead", "Roads", "storm_front"),
        "steady": ("Air", "La femme d'argent", "warm_front_haze"),
        "rising": ("Daft Punk", "Get Lucky", "golden_hour"),
    }

    for day_idx, (day_dt, regime, base_p, trend_6h) in enumerate(day_configs):
        is_winter = day_dt.month == 1
        base_temp = 4.0 if is_winter else 23.0
        # Emit 24 hourly Open-Meteo readings so t-6h exists for both 08:00 and 19:00 UTC.
        hourly_rate = trend_6h / 6.0
        for hour in range(24):
            dt = day_dt + timedelta(hours=hour)
            times.append(dt.strftime("%Y-%m-%dT%H:00"))
            # Centered around hour 12 with smooth linear trend matching exact 6h delta
            p_val = round(base_p + (hour - 12) * hourly_rate, 2)
            pressures.append(p_val)
            temps.append(round(base_temp + (2.5 if 12 <= hour <= 18 else -1.5), 2))
            precips.append(1.4 if regime == "falling" else 0.0)

        artist, title, theme = track_catalog[regime]
        season_bpm_offset = -4.0 if is_winter else 4.0
        season_valence_offset = -0.05 if is_winter else 0.05
        # Deterministic micro-variation so within-bucket variance is non-zero
        jitter = ((day_idx % 5) - 2) * 0.6

        for slot_name, hour, slot_bpm, slot_val, slot_eng, slot_spa in (
            ("morning", 8, 5.0, 0.08, 0.07, -0.08),
            ("dusk", 19, -5.0, -0.08, -0.07, 0.08),
        ):
            play_dt = day_dt + timedelta(hours=hour, minutes=20)
            bpm = round(104.0 + 1.8 * trend_6h + season_bpm_offset + slot_bpm + jitter, 1)
            valence = round(
                max(
                    0.05,
                    min(0.95, 0.52 + 0.028 * trend_6h + season_valence_offset + slot_val + jitter * 0.01),
                ),
                4,
            )
            energy = round(
                max(0.05, min(0.95, 0.58 + 0.022 * trend_6h + slot_eng + jitter * 0.01)),
                4,
            )
            spatiality = round(
                max(0.05, min(0.95, 0.62 - 0.025 * trend_6h + slot_spa - jitter * 0.01)),
                4,
            )
            scrobbles.append(
                {
                    "catalog_id": f"fixture_{day_dt.strftime('%Y%m%d')}_{slot_name}",
                    "artist": artist,
                    "title": title,
                    "played_at": play_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "weather_theme": theme,
                    "bpm_estimate": bpm,
                    "valence_estimate": valence,
                    "energy_estimate": energy,
                    "spatiality_estimate": spatiality,
                }
            )

    archive_payload: dict[str, Any] = {
        "latitude": backfill.DEFAULT_LAT,
        "longitude": backfill.DEFAULT_LON,
        "timezone": "UTC",
        "hourly": {
            "time": times,
            "pressure_msl": pressures,
            "temperature_2m": temps,
            "precipitation": precips,
        },
    }
    return scrobbles, archive_payload


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            rows.append(json.loads(line))
    return rows


def run_weather_join_report(
    *,
    fixture: bool = False,
    dry_run: bool = False,
    input_path: Path | None = None,
    joined_output_path: Path = DEFAULT_JOINED_OUTPUT,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    cache_dir: Path = DEFAULT_ARCHIVE_CACHE_DIR,
    lat: float = backfill.DEFAULT_LAT,
    lon: float = backfill.DEFAULT_LON,
    min_sample_size: int = DEFAULT_MIN_SAMPLE_SIZE,
    fetcher: backfill.FetcherFn | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Execute the weather join + empirical Pressure Sensitivity report pipeline.

    Returns a JSON-serializable dict with ``join_stats``, ``report``, ``markdown_summary``,
    and ``artifacts`` (paths written, or ``None`` in ``--dry-run`` mode).
    """
    # Always guard every writable path against touching the read-only seed corpus,
    # even in --dry-run mode so misconfigured callers fail fast.
    seed_corpus.refuse_if_seed(output_dir, operation="write pressure report into")
    seed_corpus.refuse_if_seed(joined_output_path, operation="write joined weather JSONL into")
    seed_corpus.refuse_if_seed(cache_dir, operation="cache Open-Meteo archive inside")

    enriched_rows: list[dict[str, Any]]
    join_stats: dict[str, int]
    source_label: str
    report_ts: str | None

    if fixture:
        raw_scrobbles, archive_payload = build_deterministic_fixture()
        hourly_index = backfill.index_open_meteo_hourly(archive_payload)
        enriched_rows, join_stats = backfill.join_scrobbles_with_weather(
            raw_scrobbles,
            hourly_index,
            lat=lat,
            lon=lon,
        )
        source_label = "fixture:deterministic_open_meteo_v1"
        report_ts = generated_at or FIXTURE_GENERATED_AT
    else:
        src_path = input_path or (seed_corpus.SEED_CORPUS_DIR / "track_catalog.jsonl")
        if not src_path.is_file():
            raise FileNotFoundError(f"Input scrobble JSONL not found: {src_path}")
        if dry_run:
            # Pure in-memory join without writing joined_output_path
            raw_rows = _load_jsonl(src_path)
            hours = [dt for rec in raw_rows if (dt := backfill.parse_scrobble_utc_hour(rec)) is not None]
            hourly_index = {}
            if hours:
                min_date = (min(hours) - timedelta(days=1)).date()
                max_date = max(hours).date()
                for s_str, e_str in backfill._date_chunks(min_date, max_date):
                    payload = backfill.fetch_open_meteo_archive(
                        lat,
                        lon,
                        s_str,
                        e_str,
                        fetcher=fetcher,
                        cache_dir=cache_dir,
                    )
                    hourly_index.update(backfill.index_open_meteo_hourly(payload))
            enriched_rows, join_stats = backfill.join_scrobbles_with_weather(
                raw_rows,
                hourly_index,
                lat=lat,
                lon=lon,
            )
        else:
            join_stats = backfill.backfill_jsonl_file(
                src_path,
                joined_output_path,
                lat=lat,
                lon=lon,
                fetcher=fetcher,
                cache_dir=cache_dir,
            )
            enriched_rows = _load_jsonl(joined_output_path)
        source_label = src_path.name
        report_ts = generated_at

    report: PressureSensitivityReport = build_pressure_sensitivity_report(
        enriched_rows,
        source=source_label,
        min_sample_size=min_sample_size,
        generated_at=report_ts,
    )
    markdown_summary = render_markdown_summary(report)

    artifacts: dict[str, str | None] = {
        "joined_jsonl": None,
        "report_json": None,
        "report_markdown": None,
    }

    if not dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)
        if fixture:
            fixture_joined = output_dir / "scrobbles_weather_fixture.jsonl"
            seed_corpus.refuse_if_seed(fixture_joined)
            with fixture_joined.open("w", encoding="utf-8") as fh:
                for row in enriched_rows:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            artifacts["joined_jsonl"] = str(fixture_joined)
        else:
            artifacts["joined_jsonl"] = str(joined_output_path)

        json_path = output_dir / "pressure_sensitivity_report.json"
        md_path = output_dir / "pressure_sensitivity_report.md"
        seed_corpus.write_text(json_path, report.model_dump_json(indent=2) + "\n")
        seed_corpus.write_text(md_path, markdown_summary)
        artifacts["report_json"] = str(json_path)
        artifacts["report_markdown"] = str(md_path)

    return {
        "mode": "fixture" if fixture else "corpus",
        "dry_run": dry_run,
        "join_stats": join_stats,
        "artifacts": artifacts,
        "report": report.model_dump(mode="json"),
        "markdown_summary": markdown_summary,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Join historical BaroGroove scrobbles with Open-Meteo Archive weather "
            "and compute the empirical Pressure Sensitivity Index (PSI) report."
        )
    )
    parser.add_argument(
        "--fixture",
        action="store_true",
        help="Run deterministic offline fixture corpus + synthetic Open-Meteo archive (zero network).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run join and analytics in memory without writing any files to disk.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Input scrobble JSONL (read-only; defaults to data/scrobbles/track_catalog.jsonl).",
    )
    parser.add_argument(
        "--joined-output",
        type=Path,
        default=DEFAULT_JOINED_OUTPUT,
        help="Output path for weather-joined JSONL (must be outside data/scrobbles/).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory for JSON & Markdown report outputs (default: .cache/scrobbles/pressure_report).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_ARCHIVE_CACHE_DIR,
        help="Open-Meteo archive disk cache directory (must be outside data/scrobbles/).",
    )
    parser.add_argument(
        "--lat",
        type=float,
        default=backfill.DEFAULT_LAT,
        help="Latitude in decimal degrees (default: Brussels 50.8503).",
    )
    parser.add_argument(
        "--lon",
        type=float,
        default=backfill.DEFAULT_LON,
        help="Longitude in decimal degrees (default: Brussels 4.3517).",
    )
    parser.add_argument(
        "--min-sample-size",
        type=int,
        default=DEFAULT_MIN_SAMPLE_SIZE,
        help="Minimum paired observations required before emitting PSI statistics (default: 10).",
    )
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="Stdout output format (default: json, which includes markdown_summary).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    result = run_weather_join_report(
        fixture=args.fixture,
        dry_run=args.dry_run,
        input_path=args.input,
        joined_output_path=args.joined_output,
        output_dir=args.output_dir,
        cache_dir=args.cache_dir,
        lat=args.lat,
        lon=args.lon,
        min_sample_size=args.min_sample_size,
    )
    if args.format == "markdown":
        sys.stdout.write(result["markdown_summary"])
    else:
        sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
