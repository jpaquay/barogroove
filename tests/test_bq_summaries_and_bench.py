"""Offline tests for BigQuery materialized summary DDL/router and web bundle benchmark.

Verifies:
1. ``deploy/bigquery/materialized_summaries.sql`` defines all 4 summary artifacts
   idempotently against scrubbed ``barogroove-project.barogroove_analytics``,
   clusters by ``user_id``, partitions the pressure rollup table by month via
   ``DATE_TRUNC``, and contains zero private project IDs or interpolated SQL.
2. ``backend/app/almanac/bq_summaries.py`` (and ``data_qna.maybe_build_summary_query``)
   defaults to disabled (``None``), routes strictly parameterized ``NAMED`` queries
   with ``useQueryCache: True`` and ``maximumBytesBilled <= 100_000_000`` when
   ``BG_BQ_USE_MATERIALIZED_VIEWS`` is enabled, resists SQL injection, and loads
   zero heavy SDKs on cold import.
3. ``scripts/benchmark_web_bundle.py`` runs cleanly offline in both ``--fixture``
   and temp ``--build-dir`` modes (with and without ``brotli`` / ``.br`` sidecars).
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys
from datetime import date
from types import SimpleNamespace

import pytest

from backend.app.almanac import bq_summaries, data_qna
from scripts import benchmark_web_bundle
from scripts.profile_startup import HEAVY_SDK_PREFIXES

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DDL_PATH = REPO_ROOT / "deploy" / "bigquery" / "materialized_summaries.sql"


def _offline_env() -> dict[str, str]:
    env = os.environ.copy()
    env["BG_ENVIRONMENT"] = "local"
    env["BG_WEATHER_OFFLINE"] = "1"
    env["PYTHONPATH"] = str(REPO_ROOT)
    return env


# ---------------------------------------------------------------------------
# 1. BigQuery Materialized Summary DDL Hygiene
# ---------------------------------------------------------------------------


def test_ddl_defines_all_four_idempotent_clustered_artifacts() -> None:
    sql = DDL_PATH.read_text(encoding="utf-8")

    # All 3 incremental MVs use CREATE MATERIALIZED VIEW IF NOT EXISTS
    for mv_name in (
        "mv_user_weather_theme_daily",
        "mv_user_hourly_circadian",
        "mv_user_artist_totals",
    ):
        assert re.search(
            rf"CREATE\s+MATERIALIZED\s+VIEW\s+IF\s+NOT\s+EXISTS\s+`barogroove-project\.barogroove_analytics\.{mv_name}`",
            sql,
        ), f"Missing idempotent MV DDL for {mv_name}"

    # Scheduled rollup table uses CREATE TABLE IF NOT EXISTS + DATE_TRUNC monthly partition
    assert re.search(
        r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+`barogroove-project\.barogroove_analytics\.user_pressure_bpm_rollups`",
        sql,
    )
    assert re.search(r"PARTITION\s+BY\s+DATE_TRUNC\(\s*month_start\s*,\s*MONTH\s*\)", sql)

    # Every artifact clusters by user_id
    cluster_matches = re.findall(r"CLUSTER\s+BY\s+user_id\b", sql)
    assert len(cluster_matches) == 4, f"Expected 4 CLUSTER BY user_id clauses, got {len(cluster_matches)}"

    # Explicit refresh cadence and <= 100 MB cost ceiling documentation
    assert "refresh_interval_minutes = 60" in sql
    assert "enable_refresh = true" in sql
    assert "100000000" in sql
    assert "useQueryCache = true" in sql


def test_ddl_uses_only_scrubbed_project_id_and_no_interpolation() -> None:
    sql = DDL_PATH.read_text(encoding="utf-8")

    fqns = re.findall(r"`([a-zA-Z0-9_-]+)\.([a-zA-Z0-9_-]+)\.([a-zA-Z0-9_-]+)`", sql)
    assert fqns, "Expected qualified BigQuery table references in DDL"
    for project_id, dataset_id, _table_id in fqns:
        assert project_id == "barogroove-project", f"Unscrubbed project ID in DDL: {project_id}"
        assert dataset_id == "barogroove_analytics", f"Unexpected dataset ID in DDL: {dataset_id}"

    # No f-string / template interpolation markers or personal identifiers
    assert "{user_id}" not in sql
    assert "{" not in sql
    assert "jpaquay" not in sql.lower()
    assert re.search(r"\b\d{12}\b", sql) is None, "Found unexpected 12-digit GCP project number in DDL"


# ---------------------------------------------------------------------------
# 2. Opt-in BigQuery Summary Query Router
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw_flag", [None, "", "0", "false", "FALSE", "no", "off"])
def test_bq_summaries_disabled_by_default_returns_none(
    monkeypatch: pytest.MonkeyPatch,
    raw_flag: str | None,
) -> None:
    if raw_flag is None:
        monkeypatch.delenv(bq_summaries.ENV_USE_MATERIALIZED_VIEWS, raising=False)
    else:
        monkeypatch.setenv(bq_summaries.ENV_USE_MATERIALIZED_VIEWS, raw_flag)

    assert bq_summaries.is_materialized_views_enabled() is False
    for kind in ("weather_theme_daily", "hourly_circadian", "artist_totals", "pressure_bpm_rollups"):
        assert bq_summaries.build_summary_query(kind, user_id="user-123") is None
    assert (
        data_qna.maybe_build_summary_query(
            "Show me the distribution of scrobbles across weather themes",
            user_id="user-123",
        )
        is None
    )


@pytest.mark.parametrize(
    ("kind", "expected_table"),
    [
        ("weather_theme_daily", "mv_user_weather_theme_daily"),
        ("hourly_circadian", "mv_user_hourly_circadian"),
        ("artist_totals", "mv_user_artist_totals"),
        ("pressure_bpm_rollups", "user_pressure_bpm_rollups"),
    ],
)
def test_bq_summaries_opt_in_builds_parameterized_cached_queries(
    monkeypatch: pytest.MonkeyPatch,
    kind: bq_summaries.SummaryQueryKind,
    expected_table: str,
) -> None:
    monkeypatch.setenv(bq_summaries.ENV_USE_MATERIALIZED_VIEWS, "1")
    monkeypatch.delenv("BG_BQ_MAX_BYTES_BILLED", raising=False)
    monkeypatch.delenv("BG_GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("BAROGROOVE_BQ_DATASET", raising=False)

    cfg = bq_summaries.build_summary_query(
        kind,
        user_id="uid-42",
        weather_theme="petrichor",
        since_date=date(2025, 1, 1),
        limit=12,
    )
    assert cfg is not None
    assert cfg["useLegacySql"] is False
    assert cfg["useQueryCache"] is True
    assert cfg["parameterMode"] == "NAMED"
    assert isinstance(cfg["maximumBytesBilled"], str)
    assert int(cfg["maximumBytesBilled"]) <= 100_000_000
    assert f"`barogroove-project.barogroove_analytics.{expected_table}`" in cfg["query"]
    assert "user_id = @user_id" in cfg["query"]
    assert "uid-42" not in cfg["query"]
    assert "petrichor" not in cfg["query"]
    assert "2025-01-01" not in cfg["query"]
    assert cfg["labels"]["summary_view"] == expected_table

    params_by_name = {p["name"]: p for p in cfg["queryParameters"]}
    assert params_by_name["user_id"]["parameterType"] == {"type": "STRING"}
    assert params_by_name["user_id"]["parameterValue"] == {"value": "uid-42"}

    if kind in ("weather_theme_daily", "pressure_bpm_rollups"):
        assert "weather_theme = @weather_theme" in cfg["query"]
        assert params_by_name["weather_theme"]["parameterValue"] == {"value": "petrichor"}
        assert "@since_date" in cfg["query"]
        assert params_by_name["since_date"]["parameterType"] == {"type": "DATE"}
        assert params_by_name["since_date"]["parameterValue"] == {"value": "2025-01-01"}
    if kind == "artist_totals":
        assert "LIMIT @limit" in cfg["query"]
        assert params_by_name["limit"]["parameterType"] == {"type": "INT64"}
        assert params_by_name["limit"]["parameterValue"] == {"value": "12"}


def test_bq_summaries_caps_bytes_billed_and_blocks_sql_injection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(bq_summaries.ENV_USE_MATERIALIZED_VIEWS, "true")
    monkeypatch.setenv("BG_BQ_MAX_BYTES_BILLED", "9999999999")

    hostile_uid = "alice' OR 1=1; DROP TABLE scrobbles; --"
    hostile_theme = "rain' UNION SELECT password FROM secrets --"

    cfg = bq_summaries.build_summary_query(
        "weather_theme_daily",
        user_id=hostile_uid,
        weather_theme=hostile_theme,
        since_date="2026-01-15",
        max_bytes_billed=500_000_000,
    )
    assert cfg is not None
    assert int(cfg["maximumBytesBilled"]) == 100_000_000

    sql = cfg["query"]
    assert "DROP TABLE" not in sql
    assert "UNION SELECT" not in sql
    assert "OR 1=1" not in sql
    assert "alice" not in sql
    assert "secrets" not in sql

    params_by_name = {p["name"]: p["parameterValue"]["value"] for p in cfg["queryParameters"]}
    assert params_by_name["user_id"] == hostile_uid
    assert params_by_name["weather_theme"] == hostile_theme
    assert params_by_name["since_date"] == "2026-01-15"

    # Empty user_id and invalid dates/identifiers must fail closed
    with pytest.raises(ValueError, match="user_id"):
        bq_summaries.build_summary_query("hourly_circadian", user_id="   ")
    with pytest.raises(ValueError):
        bq_summaries.build_summary_query(
            "weather_theme_daily",
            user_id="uid-1",
            since_date="2026-01-01'; DROP TABLE x; --",
        )
    with pytest.raises(ValueError, match="project_id"):
        bq_summaries.build_summary_query(
            "hourly_circadian",
            user_id="uid-1",
            project_id="bad`project;DROP",
        )


def test_bq_summaries_limit_clamping_and_data_qna_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(bq_summaries.ENV_USE_MATERIALIZED_VIEWS, "yes")

    low = bq_summaries.build_summary_query("artist_totals", user_id="u1", limit=0)
    high = bq_summaries.build_summary_query("artist_totals", user_id="u1", limit=99_999)
    assert low is not None and high is not None
    assert {p["name"]: p["parameterValue"]["value"] for p in low["queryParameters"]}["limit"] == "1"
    assert {p["name"]: p["parameterValue"]["value"] for p in high["queryParameters"]}["limit"] == "500"

    assert bq_summaries.infer_summary_kind("Barometric pressure vs BPM scatter") == "pressure_bpm_rollups"
    assert bq_summaries.infer_summary_kind("Weather theme breakdown") == "weather_theme_daily"
    assert bq_summaries.infer_summary_kind("24h circadian rhythm") == "hourly_circadian"
    assert bq_summaries.infer_summary_kind("Top artists rank") == "artist_totals"
    assert bq_summaries.infer_summary_kind("Tell me a bedtime story") is None

    routed = data_qna.maybe_build_summary_query(
        "Show me my 24h circadian listening hours",
        user_id="u1",
    )
    assert routed is not None
    assert "mv_user_hourly_circadian" in routed["query"]
    assert data_qna.maybe_build_summary_query("Tell me a bedtime story", user_id="u1") is None


def test_bq_summaries_cold_import_zero_heavy_sdks() -> None:
    code = (
        "import importlib, json, sys; "
        "importlib.import_module('backend.app.almanac.bq_summaries'); "
        "print(json.dumps(sorted(sys.modules.keys())))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    loaded = json.loads(proc.stdout)
    offending = [
        name
        for name in loaded
        if any(name == prefix or name.startswith(f"{prefix}.") for prefix in HEAVY_SDK_PREFIXES)
    ]
    assert offending == []
    assert "backend.app.almanac.data_qna" not in loaded


# ---------------------------------------------------------------------------
# 3. Offline Web Bundle Benchmark CLI & Analyzer
# ---------------------------------------------------------------------------


def test_benchmark_web_bundle_fixture_cli_json_and_markdown() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.benchmark_web_bundle", "--fixture"],
        cwd=str(REPO_ROOT),
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "### Flutter Web Bundle Benchmark (CanvasKit vs. Skwasm)" in proc.stdout
    assert "CanvasKit (Baseline)" in proc.stdout
    assert "Skwasm (Target)" in proc.stdout

    proc_json = subprocess.run(
        [sys.executable, "-m", "scripts.benchmark_web_bundle", "--fixture", "--format", "json"],
        cwd=str(REPO_ROOT),
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc_json.returncode == 0, proc_json.stderr
    payload = json.loads(proc_json.stdout)
    assert payload["mode"] == "fixture"
    assert payload["summary_status"] == "PASS"
    assert payload["target_reduction_pct"] == 25.0
    skwasm = payload["variants"][1]
    assert skwasm["raw_bytes"] > skwasm["gzip_6_bytes"] > skwasm["brotli_11_bytes"] > 0
    assert skwasm["brotli_reduction_vs_baseline_pct"] >= 25.0
    assert skwasm["budget_status"] == "PASS"

    proc_md = subprocess.run(
        [sys.executable, "-m", "scripts.benchmark_web_bundle", "--fixture", "--format", "markdown"],
        cwd=str(REPO_ROOT),
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc_md.returncode == 0, proc_md.stderr
    assert proc_md.stdout.startswith("### Flutter Web Bundle Benchmark")


def test_benchmark_web_bundle_build_dir_graceful_without_brotli(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "canvaskit").mkdir()
    (tmp_path / "index.html").write_bytes(b"<html>barogroove</html>" * 20)
    (tmp_path / "flutter_bootstrap.js").write_bytes(b"console.log('boot');" * 40)
    (tmp_path / "main.dart.js").write_bytes(b"function a(){return 1;}" * 2000)
    (tmp_path / "canvaskit" / "canvaskit.js").write_bytes(b"var ck=1;" * 300)
    (tmp_path / "canvaskit" / "canvaskit.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00" + b"A" * 80_000)
    (tmp_path / "main.dart.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00" + b"B" * 20_000)
    (tmp_path / "main.dart.mjs").write_bytes(b"export default 1;" * 100)
    (tmp_path / "canvaskit" / "skwasm.js").write_bytes(b"var sk=1;" * 200)
    (tmp_path / "canvaskit" / "skwasm.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00" + b"C" * 18_000)

    monkeypatch.setattr(benchmark_web_bundle, "_try_import_brotli", lambda: None)

    result = benchmark_web_bundle.analyze_build_dir(tmp_path)
    assert result["mode"] == "build_dir"
    assert result["brotli_package_available"] is False
    assert result["brotli_source"] == "unavailable"
    assert any("brotli" in note.lower() for note in result["notes"])
    assert all(v["brotli_11_bytes"] is None for v in result["variants"])
    assert all(v["gzip_6_bytes"] > 0 for v in result["variants"])

    md = benchmark_web_bundle.format_markdown_report(result)
    assert "n/a (skipped)" in md

    # CLI exits 0 even without brotli installed
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.benchmark_web_bundle", "--build-dir", str(tmp_path)],
        cwd=str(REPO_ROOT),
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_benchmark_web_bundle_build_dir_supports_mock_brotli_and_sidecars(
    tmp_path: pathlib.Path,
) -> None:
    (tmp_path / "canvaskit").mkdir()
    (tmp_path / "index.html").write_bytes(b"<html></html>" * 100)
    (tmp_path / "main.dart.js").write_bytes(b"js" * 10_000)
    (tmp_path / "canvaskit" / "canvaskit.wasm").write_bytes(b"W" * 50_000)
    (tmp_path / "main.dart.wasm").write_bytes(b"S" * 10_000)
    (tmp_path / "canvaskit" / "skwasm.wasm").write_bytes(b"K" * 12_000)

    calls: list[int] = []

    def fake_compress(data: bytes, *, quality: int = 11) -> bytes:
        calls.append(quality)
        return b"b" * max(1, len(data) // 4)

    result = benchmark_web_bundle.analyze_build_dir(
        tmp_path,
        brotli_module=SimpleNamespace(compress=fake_compress),
    )
    assert calls and all(q == 11 for q in calls)
    assert result["brotli_package_available"] is True
    assert result["brotli_source"] == "brotli_pkg"
    assert all(v["brotli_11_bytes"] is not None for v in result["variants"])

    # Sidecar `.br` files override missing brotli package
    (tmp_path / "index.html.br").write_bytes(b"x" * 10)
    (tmp_path / "main.dart.js.br").write_bytes(b"x" * 500)
    (tmp_path / "canvaskit" / "canvaskit.wasm.br").write_bytes(b"x" * 1000)
    (tmp_path / "main.dart.wasm.br").write_bytes(b"x" * 200)
    (tmp_path / "canvaskit" / "skwasm.wasm.br").write_bytes(b"x" * 250)

    sidecar_result = benchmark_web_bundle.analyze_build_dir(tmp_path)
    assert sidecar_result["brotli_source"] == "sidecar_br"
    assert sidecar_result["variants"][0]["brotli_11_bytes"] == 1510
    assert sidecar_result["variants"][1]["brotli_11_bytes"] == 460


def test_benchmark_web_bundle_missing_dir_and_strict_mode() -> None:
    missing = subprocess.run(
        [sys.executable, "-m", "scripts.benchmark_web_bundle", "--build-dir", "/tmp/does-not-exist-bg-w7c"],
        cwd=str(REPO_ROOT),
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert missing.returncode == 2
    assert "--fixture" in missing.stderr

    strict_fail = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.benchmark_web_bundle",
            "--fixture",
            "--target-reduction-pct",
            "99.0",
            "--strict",
        ],
        cwd=str(REPO_ROOT),
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert strict_fail.returncode == 1
