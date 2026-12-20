"""Performance & cost guardrails for Cloud Run cold-start and BigQuery OLAP.

Verifies:
1. Zero eager top-level imports of heavy SDKs (``google.cloud.*``, ``google.auth``,
   ``firebase_admin``, ``mcp``, ``grpc``, ``vertexai``) on cold import of core
   modules and ``backend.app.main:app``.
2. Explicit BigQuery ``useQueryCache: True`` and safe ``maximumBytesBilled``
   (<= 100 MB default, configurable via env or override) in query configuration
   builders and REST payloads.
3. Offline ``scripts/profile_startup.py --check`` exits 0 and emits valid JSON
   and Markdown reports.
"""

from __future__ import annotations

import ast
import json
import os
import pathlib
import subprocess
import sys
from typing import Any
from unittest.mock import patch

import pytest

from backend.app.almanac import data_qna, scrobbles, seed_corpus
from scripts.profile_startup import HEAVY_SDK_PREFIXES

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

_FORBIDDEN_TOP_LEVEL_PREFIXES = (
    "google",
    "firebase_admin",
    "mcp",
    "grpc",
    "vertexai",
)


def _offline_env() -> dict[str, str]:
    env = os.environ.copy()
    env["BG_ENVIRONMENT"] = "local"
    env["BG_WEATHER_OFFLINE"] = "1"
    env["PYTHONPATH"] = str(REPO_ROOT)
    return env


def _cold_import_loaded_modules(module_name: str, attr: str | None = None) -> list[str]:
    """Import ``module_name`` in a clean subprocess and return sorted ``sys.modules`` keys."""
    if attr == "create_app":
        attr_stmt = "mod.create_app(); "
    elif attr:
        attr_stmt = f"getattr(mod, {attr!r}); "
    else:
        attr_stmt = ""
    code = (
        "import importlib, json, sys; "
        f"mod = importlib.import_module({module_name!r}); "
        + attr_stmt
        + "print(json.dumps(sorted(sys.modules.keys())))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(proc.stdout)


# ---------------------------------------------------------------------------
# 1. Cold-Start Heavy SDK Lazy-Import Guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("module_name", "attr"),
    [
        ("backend.app.gcp_auth", None),
        ("backend.app.almanac.data_qna", None),
        ("backend.app.dataviz.engine", None),
        ("backend.app.main", "create_app"),
        ("app", "app"),
    ],
)
def test_cold_import_loads_zero_heavy_sdks(module_name: str, attr: str | None) -> None:
    """Cold importing core modules and FastAPI app must not load heavy GCP/Firebase/MCP SDKs."""
    loaded = _cold_import_loaded_modules(module_name, attr=attr)
    offending = [
        name
        for name in loaded
        if any(name == prefix or name.startswith(f"{prefix}.") for prefix in HEAVY_SDK_PREFIXES)
    ]
    assert offending == [], f"Cold import of {module_name} eagerly loaded heavy SDK(s): {offending}"


def test_cold_import_data_qna_and_dataviz_defer_heavy_internal_modules() -> None:
    """data_qna and dataviz.engine must defer importing scrobbles and gemini_client until call time."""
    qna_loaded = _cold_import_loaded_modules("backend.app.almanac.data_qna")
    assert "backend.app.almanac.scrobbles" not in qna_loaded
    assert "backend.app.gemini_client" not in qna_loaded

    dataviz_loaded = _cold_import_loaded_modules("backend.app.dataviz.engine")
    assert "backend.app.almanac.scrobbles" not in dataviz_loaded
    assert "backend.app.gemini_client" not in dataviz_loaded


@pytest.mark.parametrize(
    "rel_path",
    [
        "backend/app/gcp_auth.py",
        "backend/app/almanac/data_qna.py",
        "backend/app/dataviz/engine.py",
    ],
)
def test_no_top_level_heavy_sdk_imports_in_ast(rel_path: str) -> None:
    """AST guard ensuring module scope has zero eager imports of google/firebase_admin/mcp."""
    source = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    tree = ast.parse(source, filename=rel_path)

    violations: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if any(
                    alias.name == p or alias.name.startswith(f"{p}.") for p in _FORBIDDEN_TOP_LEVEL_PREFIXES
                ):
                    violations.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if any(mod == p or mod.startswith(f"{p}.") for p in _FORBIDDEN_TOP_LEVEL_PREFIXES):
                violations.append(f"from {mod} import ...")

    assert violations == [], f"{rel_path} has eager top-level heavy SDK imports: {violations}"


# ---------------------------------------------------------------------------
# 2. BigQuery Cost Guardrails (useQueryCache & maximumBytesBilled)
# ---------------------------------------------------------------------------


def test_bq_query_config_defaults_enforce_cache_and_100mb_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """build_bq_query_config must set useQueryCache=True and maximumBytesBilled <= 100 MB."""
    monkeypatch.delenv("BG_BQ_MAX_BYTES_BILLED", raising=False)

    assert data_qna.DEFAULT_BQ_MAX_BYTES_BILLED <= 100_000_000

    cfg = data_qna.build_bq_query_config(
        "SELECT COUNT(*) FROM `barogroove-project.barogroove_analytics.scrobbles`"
    )
    assert cfg["useLegacySql"] is False
    assert cfg["useQueryCache"] is True
    assert isinstance(cfg["maximumBytesBilled"], str)
    assert int(cfg["maximumBytesBilled"]) == data_qna.DEFAULT_BQ_MAX_BYTES_BILLED
    assert int(cfg["maximumBytesBilled"]) <= 100_000_000
    assert cfg["labels"]["app"] == "barogroove"
    assert "queryParameters" not in cfg


def test_bq_query_config_supports_env_override_and_named_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """maximumBytesBilled is configurable via BG_BQ_MAX_BYTES_BILLED or override, and keeps named params."""
    monkeypatch.setenv("BG_BQ_MAX_BYTES_BILLED", "50000000")
    params = [
        {
            "name": "artists",
            "parameterType": {"type": "ARRAY", "arrayType": {"type": "STRING"}},
            "parameterValue": {"arrayValues": [{"value": "stromae"}]},
        }
    ]
    cfg = data_qna.build_bq_query_config(
        "SELECT artist FROM `barogroove-project.barogroove_analytics.scrobbles` WHERE artist_norm IN UNNEST(@artists)",
        query_parameters=params,
        labels={"surface": "almanac"},
    )
    assert cfg["useQueryCache"] is True
    assert cfg["maximumBytesBilled"] == "50000000"
    assert cfg["parameterMode"] == "NAMED"
    assert cfg["queryParameters"] == params
    assert cfg["labels"] == {"app": "barogroove", "surface": "almanac"}

    # Explicit override beats env var; invalid/non-positive values fall back safely.
    cfg_override = data_qna.build_bq_query_config("SELECT 1", max_bytes_billed=25_000_000)
    assert cfg_override["maximumBytesBilled"] == "25000000"

    monkeypatch.setenv("BG_BQ_MAX_BYTES_BILLED", "not-an-int")
    assert data_qna.get_bq_max_bytes_billed() == data_qna.DEFAULT_BQ_MAX_BYTES_BILLED
    assert data_qna.get_bq_max_bytes_billed(override=0) == data_qna.DEFAULT_BQ_MAX_BYTES_BILLED
    assert data_qna.get_bq_max_bytes_billed(override=-10) == data_qna.DEFAULT_BQ_MAX_BYTES_BILLED


def test_scrobbles_bq_rest_payload_enforces_cache_and_bytes_ceiling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """scrobbles._run_bigquery_rest_query_cached must send useQueryCache=True and maximumBytesBilled <= 100 MiB."""
    monkeypatch.setattr(seed_corpus, "RUNTIME_CACHE_DIR", tmp_path)
    scrobbles.clear_bq_cache()

    captured_body: dict[str, Any] = {}

    class _FakeResp:
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {
                    "schema": {"fields": [{"name": "cnt", "type": "INTEGER"}]},
                    "rows": [{"f": [{"v": "7"}]}],
                    "cacheHit": True,
                    "totalBytesBilled": "0",
                }
            ).encode("utf-8")

    def fake_urlopen(req: Any, timeout: float = 16.0) -> _FakeResp:
        captured_body.update(json.loads(req.data.decode("utf-8")))
        return _FakeResp()

    with (
        patch.object(scrobbles, "_get_gcp_token", return_value="fake-token"),
        patch("urllib.request.urlopen", side_effect=fake_urlopen),
    ):
        rows, status, bytes_billed, cost_usd = scrobbles._run_bigquery_rest_query_cached(
            "SELECT COUNT(*) AS cnt FROM `barogroove-project.barogroove_analytics.scrobbles`"
        )

    assert rows == [{"cnt": 7}]
    assert status == "BQ_CACHE_HIT"
    assert bytes_billed == 0
    assert cost_usd == 0.0
    assert captured_body["useLegacySql"] is False
    assert captured_body["useQueryCache"] is True
    assert int(captured_body["maximumBytesBilled"]) <= 104_857_600
    scrobbles.clear_bq_cache()


# ---------------------------------------------------------------------------
# 3. Offline Startup Profiler CLI & --check Guard
# ---------------------------------------------------------------------------


def test_profile_startup_cli_check_exits_zero() -> None:
    """`scripts/profile_startup.py --check` must exit 0 and emit valid JSON + Markdown."""
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.profile_startup", "--check"],
        cwd=str(REPO_ROOT),
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, (
        f"profile_startup --check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "### BaroGroove Cold-Start Profile" in proc.stdout
    assert "| Heavy SDK Prefix | Loaded at Import? | Matched Modules |" in proc.stdout

    # JSON-only mode must parse cleanly and confirm zero heavy SDKs loaded.
    proc_json = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "profile_startup.py"), "--check", "--format", "json"],
        cwd=str(REPO_ROOT),
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc_json.returncode == 0, proc_json.stderr
    payload = json.loads(proc_json.stdout)
    assert payload["target"] == "backend.app.main:app"
    assert payload["passed"] is True
    assert payload["heavy_sdks_loaded"] == []
    assert payload["import_ms"] > 0.0
