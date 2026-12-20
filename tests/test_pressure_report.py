"""Offline unit & regression tests for BG-W5A:
- Pure empirical Pressure Sensitivity Index analytics (backend/app/dataviz/pressure_report.py)
- Bucketed BPM/valence/energy/spatiality deltas across falling (<-4), steady, rising (>+4 hPa/6h)
- Slope, Pearson r, PSI (|r|), Student's t two-tailed p-value approximation, and sample-size guard
- Seasonal (winter vs summer) and time-of-day (dusk vs morning) stratification
- Offline-first deterministic CLI runner (scripts/run_weather_join_report.py)
- Read-only data/scrobbles/ seed-corpus write refusal & --dry-run / --fixture hermeticity
"""

from __future__ import annotations

import json
import math
import pathlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from backend.app.almanac import seed_corpus
from backend.app.dataviz import pressure_report as pr
from scripts import run_weather_join_report as runner

# ---------------------------------------------------------------------------
# 1. Bucket, Season, and Time-of-Day Classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("trend", "expected"),
    [
        (-8.5, "falling"),
        (-4.01, "falling"),
        (-4.0, "steady"),
        (0.0, "steady"),
        (4.0, "steady"),
        (4.01, "rising"),
        (9.2, "rising"),
        (None, None),
        (float("nan"), None),
        (float("inf"), None),
    ],
)
def test_classify_pressure_bucket_boundaries(trend: float | None, expected: str | None) -> None:
    assert pr.classify_pressure_bucket(trend) == expected


@pytest.mark.parametrize(
    ("month", "expected_season"),
    [
        (12, "winter"),
        (1, "winter"),
        (2, "winter"),
        (3, "spring"),
        (5, "spring"),
        (6, "summer"),
        (7, "summer"),
        (8, "summer"),
        (9, "autumn"),
        (11, "autumn"),
    ],
)
def test_classify_season(month: int, expected_season: str) -> None:
    assert pr.classify_season(datetime(2025, month, 15, 12, 0, tzinfo=UTC)) == expected_season


@pytest.mark.parametrize(
    ("hour", "expected_tod"),
    [
        (0, "night"),
        (5, "night"),
        (6, "morning"),
        (11, "morning"),
        (12, "afternoon"),
        (16, "afternoon"),
        (17, "dusk"),
        (21, "dusk"),
        (22, "night"),
        (23, "night"),
    ],
)
def test_classify_time_of_day(hour: int, expected_tod: str) -> None:
    assert pr.classify_time_of_day(datetime(2025, 4, 10, hour, 30, tzinfo=UTC)) == expected_tod


# ---------------------------------------------------------------------------
# 2. PSI Math, p-value Approximation & Sample Size Guard
# ---------------------------------------------------------------------------


def test_compute_metric_sensitivity_perfect_positive_and_negative_linear() -> None:
    xs = [-6.0 + i * 1.2 for i in range(12)]
    ys_pos = [100.0 + 2.5 * x for x in xs]
    ys_neg = [100.0 - 1.5 * x for x in xs]

    pos = pr.compute_metric_sensitivity(
        xs, ys_pos, x_variable="pressure_trend_6h", y_variable="bpm", min_sample_size=10
    )
    assert pos.sufficient_sample is True
    assert pos.sample_size == 12
    assert pos.slope == pytest.approx(2.5, abs=1e-5)
    assert pos.intercept == pytest.approx(100.0, abs=1e-4)
    assert pos.pearson_r == 1.0
    assert pos.psi == 1.0
    assert pos.r_squared == 1.0
    assert pos.p_value == 0.0
    assert pos.significant_p05 is True

    neg = pr.compute_metric_sensitivity(
        xs, ys_neg, x_variable="pressure_trend_6h", y_variable="bpm", min_sample_size=10
    )
    assert neg.sufficient_sample is True
    assert neg.slope == pytest.approx(-1.5, abs=1e-5)
    assert neg.pearson_r == -1.0
    assert neg.psi == 1.0
    assert neg.p_value == 0.0
    assert neg.significant_p05 is True


def test_compute_metric_sensitivity_sample_size_guard() -> None:
    xs = [-5.0, -2.0, 0.0, 2.0, 5.0]
    ys = [90.0, 96.0, 100.0, 104.0, 110.0]

    guarded = pr.compute_metric_sensitivity(
        xs, ys, x_variable="pressure_trend_6h", y_variable="bpm", min_sample_size=10
    )
    assert guarded.sufficient_sample is False
    assert guarded.sample_size == 5
    assert guarded.slope is None
    assert guarded.pearson_r is None
    assert guarded.psi is None
    assert guarded.p_value is None
    assert guarded.significant_p05 is False
    assert guarded.note is not None and "Insufficient sample size" in guarded.note

    unguarded = pr.compute_metric_sensitivity(
        xs, ys, x_variable="pressure_trend_6h", y_variable="bpm", min_sample_size=5
    )
    assert unguarded.sufficient_sample is True
    assert unguarded.psi == 1.0


def test_compute_metric_sensitivity_zero_variance_degrades_honestly() -> None:
    xs_const = [0.0] * 12
    ys = [90.0 + i for i in range(12)]
    res_x = pr.compute_metric_sensitivity(
        xs_const, ys, x_variable="pressure_trend_6h", y_variable="bpm", min_sample_size=10
    )
    assert res_x.sufficient_sample is True
    assert res_x.slope is None
    assert res_x.psi is None
    assert res_x.note is not None and "Zero variance" in res_x.note

    xs = [float(i) for i in range(12)]
    ys_const = [100.0] * 12
    res_y = pr.compute_metric_sensitivity(
        xs, ys_const, x_variable="pressure_trend_6h", y_variable="bpm", min_sample_size=10
    )
    assert res_y.slope == 0.0
    assert res_y.pearson_r == 0.0
    assert res_y.psi == 0.0
    assert res_y.p_value == 1.0
    assert res_y.significant_p05 is False


def test_two_tailed_t_pvalue_matches_known_critical_values() -> None:
    # df=10, t=2.228139 => two-tailed p == 0.05
    assert pr.two_tailed_t_pvalue(2.228139, 10) == pytest.approx(0.05, abs=1e-4)
    # df=30, t=2.042272 => two-tailed p == 0.05
    assert pr.two_tailed_t_pvalue(2.042272, 30) == pytest.approx(0.05, abs=1e-4)
    # df=10, t=0 => p == 1.0
    assert pr.two_tailed_t_pvalue(0.0, 10) == 1.0
    # Symmetry: negative t gives identical two-tailed p-value
    assert pr.two_tailed_t_pvalue(-2.228139, 10) == pytest.approx(
        pr.two_tailed_t_pvalue(2.228139, 10), abs=1e-12
    )


# ---------------------------------------------------------------------------
# 3. End-to-End Report: Buckets, Deltas & Stratification
# ---------------------------------------------------------------------------


def test_build_report_buckets_deltas_and_stratification() -> None:
    records: list[dict[str, Any]] = []
    # Falling glass (winter dusk): low BPM/valence/energy, high spatiality
    for i in range(6):
        records.append(
            {
                "played_at": f"2025-01-{10 + i:02d}T19:15:00Z",
                "pressure_msl": 996.0 + i * 0.5,
                "pressure_trend_6h": -6.0 - i * 0.2,
                "bpm_estimate": 88.0 + i * 0.5,
                "valence_estimate": 0.30,
                "energy_estimate": 0.40,
                "spatiality_estimate": 0.80,
            }
        )
    # Steady glass (winter morning): mid values
    for i in range(6):
        records.append(
            {
                "played_at": f"2025-01-{10 + i:02d}T08:15:00Z",
                "pressure_msl": 1013.0 + i * 0.2,
                "pressure_trend_6h": 0.0 + (i - 2.5) * 0.4,
                "bpm_estimate": 104.0,
                "valence_estimate": 0.50,
                "energy_estimate": 0.55,
                "spatiality_estimate": 0.60,
            }
        )
    # Rising glass (summer morning): high BPM/valence/energy, lower spatiality
    for i in range(6):
        records.append(
            {
                "played_at": f"2025-07-{10 + i:02d}T09:15:00Z",
                "pressure_msl": 1024.0 + i * 0.5,
                "pressure_trend_6h": 6.0 + i * 0.2,
                "bpm_estimate": 120.0 + i * 0.5,
                "valence_estimate": 0.75,
                "energy_estimate": 0.80,
                "spatiality_estimate": 0.40,
            }
        )
    # One unmatched record (no pressure) & one missing trend
    records.append({"played_at": "2025-04-01T12:00:00Z", "bpm_estimate": 110.0})
    records.append({"played_at": "2025-04-02T12:00:00Z", "pressure_msl": 1012.0, "bpm_estimate": 110.0})

    report = pr.build_pressure_sensitivity_report(
        records,
        source="unit_test",
        min_sample_size=6,
        generated_at="2026-01-01T00:00:00Z",
    )

    assert report.total_records == 20
    assert report.weather_matched_records == 19
    assert report.trend_tagged_records == 18

    # Buckets ordered falling, steady, rising
    assert [b.bucket for b in report.pressure_buckets] == ["falling", "steady", "rising"]
    falling, steady, rising = report.pressure_buckets
    assert falling.count == 6 and steady.count == 6 and rising.count == 6

    # Falling has lower BPM/valence/energy and higher spatiality than steady & rising
    assert report.bucket_deltas.falling_minus_steady.bpm is not None
    assert report.bucket_deltas.falling_minus_steady.bpm < 0
    assert report.bucket_deltas.rising_minus_steady.bpm is not None
    assert report.bucket_deltas.rising_minus_steady.bpm > 0
    assert report.bucket_deltas.falling_minus_rising.bpm is not None
    assert report.bucket_deltas.falling_minus_rising.bpm < -25.0
    assert report.bucket_deltas.falling_minus_rising.valence == pytest.approx(-0.45, abs=1e-4)
    assert report.bucket_deltas.falling_minus_rising.energy == pytest.approx(-0.40, abs=1e-4)
    assert report.bucket_deltas.falling_minus_rising.spatiality == pytest.approx(0.40, abs=1e-4)

    # Strong positive trend-vs-BPM sensitivity
    assert report.headline_psi.sufficient_sample is True
    assert report.headline_psi.slope is not None and report.headline_psi.slope > 2.0
    assert report.headline_psi.psi is not None and report.headline_psi.psi > 0.95
    assert report.headline_psi.significant_p05 is True
    assert set(report.metric_sensitivities.keys()) == {"bpm", "valence", "energy", "spatiality"}
    assert report.metric_sensitivities["spatiality"].pearson_r is not None
    assert report.metric_sensitivities["spatiality"].pearson_r < -0.9

    # Seasonal stratification (winter vs summer)
    seasons = {s.stratum: s for s in report.seasonal_stratification}
    assert seasons["winter"].count == 12
    assert seasons["summer"].count == 6
    assert report.winter_vs_summer_deltas.bpm is not None
    assert report.winter_vs_summer_deltas.bpm < 0

    # Time-of-day stratification (dusk vs morning)
    tods = {t.stratum: t for t in report.time_of_day_stratification}
    assert tods["dusk"].count == 6
    assert tods["morning"].count == 12
    assert report.dusk_vs_morning_deltas.bpm is not None
    assert report.dusk_vs_morning_deltas.bpm < 0
    assert report.dusk_vs_morning_deltas.spatiality is not None
    assert report.dusk_vs_morning_deltas.spatiality > 0

    # Markdown summary includes all required sections
    md = pr.render_markdown_summary(report)
    assert "# BaroGroove Empirical Pressure Sensitivity Report" in md
    assert "## 1. Headline Pressure Sensitivity Index (PSI)" in md
    assert "## 2. Barometric Regime Buckets" in md
    assert "## 3. Seasonal Stratification (Winter vs Summer)" in md
    assert "## 4. Time-of-Day Stratification (Dusk vs Morning)" in md


# ---------------------------------------------------------------------------
# 4. Offline CLI Runner (--fixture, --dry-run, Determinism, Seed-Corpus Guard)
# ---------------------------------------------------------------------------


def test_runner_fixture_mode_writes_valid_json_and_markdown_deterministically(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "pressure_report"
    exit_code = runner.main(["--fixture", "--output-dir", str(out_dir)])
    assert exit_code == 0

    stdout_payload = json.loads(capsys.readouterr().out)
    assert stdout_payload["mode"] == "fixture"
    assert stdout_payload["dry_run"] is False
    assert stdout_payload["join_stats"]["total"] == 72
    assert stdout_payload["join_stats"]["matched"] == 72
    assert stdout_payload["join_stats"]["unmatched"] == 0

    json_file = pathlib.Path(stdout_payload["artifacts"]["report_json"])
    md_file = pathlib.Path(stdout_payload["artifacts"]["report_markdown"])
    joined_file = pathlib.Path(stdout_payload["artifacts"]["joined_jsonl"])
    assert json_file.is_file()
    assert md_file.is_file()
    assert joined_file.is_file()

    persisted_report = json.loads(json_file.read_text(encoding="utf-8"))
    assert persisted_report["headline_psi"]["sufficient_sample"] is True
    assert persisted_report["headline_psi"]["psi"] > 0.7
    assert persisted_report["headline_psi"]["significant_p05"] is True
    assert "# BaroGroove Empirical Pressure Sensitivity Report" in md_file.read_text(encoding="utf-8")

    # Second run into another directory produces byte-identical JSON & Markdown
    out_dir_2 = tmp_path / "pressure_report_2"
    runner.main(["--fixture", "--output-dir", str(out_dir_2)])
    capsys.readouterr()
    assert (out_dir_2 / "pressure_sensitivity_report.json").read_text(
        encoding="utf-8"
    ) == json_file.read_text(encoding="utf-8")
    assert (out_dir_2 / "pressure_sensitivity_report.md").read_text(encoding="utf-8") == md_file.read_text(
        encoding="utf-8"
    )


def test_runner_dry_run_writes_no_files(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    out_dir = tmp_path / "should_not_exist"
    exit_code = runner.main(["--fixture", "--dry-run", "--output-dir", str(out_dir)])
    assert exit_code == 0
    assert not out_dir.exists()

    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert payload["artifacts"] == {"joined_jsonl": None, "report_json": None, "report_markdown": None}
    assert payload["report"]["trend_tagged_records"] == 72
    assert "Falling minus Rising deltas" in payload["markdown_summary"]


def test_runner_markdown_stdout_format(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = runner.main(
        ["--fixture", "--dry-run", "--output-dir", str(tmp_path / "md"), "--format", "markdown"]
    )
    assert exit_code == 0
    out = capsys.readouterr().out
    assert out.startswith("# BaroGroove Empirical Pressure Sensitivity Report")
    assert "Dusk minus Morning deltas" in out


def test_runner_refuses_writes_into_seed_corpus() -> None:
    with pytest.raises(seed_corpus.SeedCorpusWriteRefused):
        runner.run_weather_join_report(
            fixture=True,
            output_dir=seed_corpus.SEED_CORPUS_DIR / "pressure_report",
        )

    with pytest.raises(seed_corpus.SeedCorpusWriteRefused):
        runner.run_weather_join_report(
            fixture=True,
            dry_run=True,
            joined_output_path=seed_corpus.SEED_CORPUS_DIR / "scrobbles_weather.jsonl",
        )


def test_runner_corpus_mode_offline_with_injected_fetcher(tmp_path: pathlib.Path) -> None:
    input_file = tmp_path / "input_scrobbles.jsonl"
    joined_file = tmp_path / "joined.jsonl"
    out_dir = tmp_path / "out"
    cache_dir = tmp_path / "om_cache"

    start = datetime(2025, 2, 1, 0, 0, tzinfo=UTC)
    rows = [
        {
            "catalog_id": f"rec_{i}",
            "artist": "Portishead",
            "title": f"Track {i}",
            "played_at": (start + timedelta(hours=6 + i)).strftime("%Y-%m-%dT%H:10:00Z"),
            "bpm_estimate": 90 + i * 2,
            "valence_estimate": 0.35 + i * 0.03,
            "energy_estimate": 0.45 + i * 0.02,
            "spatiality_estimate": 0.75 - i * 0.02,
        }
        for i in range(12)
    ]
    input_file.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    def fake_fetcher(_url: str) -> dict[str, Any]:
        times: list[str] = []
        pressures: list[float] = []
        temps: list[float] = []
        precips: list[float] = []
        for h in range(24):
            dt = start + timedelta(hours=h)
            times.append(dt.strftime("%Y-%m-%dT%H:00"))
            # Quadratic rise so 6h trend varies smoothly across observations
            pressures.append(round(995.0 + 0.08 * h * h, 2))
            temps.append(7.5)
            precips.append(0.0)
        return {
            "hourly": {
                "time": times,
                "pressure_msl": pressures,
                "temperature_2m": temps,
                "precipitation": precips,
            }
        }

    result = runner.run_weather_join_report(
        fixture=False,
        input_path=input_file,
        joined_output_path=joined_file,
        output_dir=out_dir,
        cache_dir=cache_dir,
        fetcher=fake_fetcher,
        min_sample_size=10,
        generated_at="2026-01-01T00:00:00Z",
    )

    assert result["mode"] == "corpus"
    assert result["join_stats"] == {"total": 12, "matched": 12, "unmatched": 0}
    assert result["report"]["headline_psi"]["sufficient_sample"] is True
    assert math.isfinite(result["report"]["headline_psi"]["slope"])
    assert joined_file.is_file()
    assert (out_dir / "pressure_sensitivity_report.json").is_file()
    assert (out_dir / "pressure_sensitivity_report.md").is_file()
