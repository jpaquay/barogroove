"""Zero-network offline Cloud Run cold-start import profiler for BaroGroove.

Measures the cold import latency of ``backend.app.main:app`` (or another
``module:attr`` target) and inspects ``sys.modules`` to verify that heavy
Google Cloud, Firebase Admin, gRPC, and MCP SDKs are NOT eagerly imported at
module startup.

Usage::

    BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.profile_startup
    BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.profile_startup --check
    BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python scripts/profile_startup.py --format json
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

# Ensure repo root is importable when invoked as `python scripts/profile_startup.py`.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

#: Heavy SDK top-level module prefixes that must remain lazily imported on cold start.
HEAVY_SDK_PREFIXES: tuple[str, ...] = (
    "google.cloud",
    "google.auth",
    "google.oauth2",
    "firebase_admin",
    "mcp",
    "grpc",
    "vertexai",
)


def _matches_prefix(module_name: str, prefix: str) -> bool:
    return module_name == prefix or module_name.startswith(f"{prefix}.")


def inspect_heavy_sdks(
    loaded_modules: dict[str, Any] | None = None,
    prefixes: tuple[str, ...] = HEAVY_SDK_PREFIXES,
) -> dict[str, dict[str, Any]]:
    """Return per-prefix load status and matched module names from ``sys.modules``."""
    modules = sys.modules if loaded_modules is None else loaded_modules
    names = sorted(modules.keys())
    report: dict[str, dict[str, Any]] = {}
    for prefix in prefixes:
        matched = [name for name in names if _matches_prefix(name, prefix)]
        report[prefix] = {
            "loaded": bool(matched),
            "count": len(matched),
            "modules": matched[:10],
        }
    return report


def profile_cold_import(
    target: str = "backend.app.main:app",
    *,
    max_ms: float | None = None,
) -> dict[str, Any]:
    """Measure cold import duration of ``module[:attr]`` and inspect heavy SDKs.

    Forces offline/local defaults if not already set in the environment so no
    network call or credential lookup occurs during profiling.
    """
    os.environ.setdefault("BG_ENVIRONMENT", "local")
    os.environ.setdefault("BG_WEATHER_OFFLINE", "1")

    module_name, _, attr_name = target.partition(":")
    already_loaded = module_name in sys.modules
    modules_before = len(sys.modules)

    t0 = time.perf_counter()
    mod = importlib.import_module(module_name)
    if attr_name:
        if hasattr(mod, attr_name):
            obj = getattr(mod, attr_name)
            if attr_name == "create_app" and callable(obj):
                obj()
        elif attr_name == "app" and hasattr(mod, "create_app") and callable(mod.create_app):
            mod.create_app()
        else:
            raise AttributeError(f"module {module_name!r} has no attribute {attr_name!r}")
    import_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    modules_after = len(sys.modules)
    sdk_status = inspect_heavy_sdks()
    heavy_loaded = sorted({m for entry in sdk_status.values() for m in entry["modules"]})

    within_budget = True if max_ms is None else import_ms <= max_ms
    passed = (len(heavy_loaded) == 0) and within_budget

    return {
        "target": target,
        "import_ms": import_ms,
        "already_loaded": already_loaded,
        "modules_before": modules_before,
        "modules_after": modules_after,
        "modules_delta": modules_after - modules_before,
        "heavy_sdks": sdk_status,
        "heavy_sdks_loaded": heavy_loaded,
        "max_ms_budget": max_ms,
        "passed": passed,
        "python_version": sys.version.split()[0],
        "environment": {
            "BG_ENVIRONMENT": os.environ.get("BG_ENVIRONMENT", ""),
            "BG_WEATHER_OFFLINE": os.environ.get("BG_WEATHER_OFFLINE", ""),
        },
    }


def format_markdown_report(result: dict[str, Any]) -> str:
    """Render a concise Markdown summary table of startup latency and SDK load status."""
    lines: list[str] = [
        "### BaroGroove Cold-Start Profile",
        "",
        f"- **Target**: `{result['target']}`",
        f"- **Cold import time**: `{result['import_ms']:.2f} ms`",
        f"- **Modules loaded**: `{result['modules_after']}` (delta `+{result['modules_delta']}`)",
        f"- **Status**: `{'PASS' if result['passed'] else 'FAIL'}`",
        "",
        "| Heavy SDK Prefix | Loaded at Import? | Matched Modules |",
        "| :--- | :---: | :---: |",
    ]
    for prefix, info in result["heavy_sdks"].items():
        status = "YES (FAIL)" if info["loaded"] else "NO (OK)"
        lines.append(f"| `{prefix}` | {status} | {info['count']} |")
    return "\n".join(lines)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Measure offline cold-start import latency and guard against eager heavy SDK imports."
    )
    parser.add_argument(
        "--target",
        default="backend.app.main:app",
        help="Module[:attr] target to import (default: backend.app.main:app).",
    )
    parser.add_argument(
        "--format",
        choices=("both", "json", "markdown"),
        default="both",
        help="Output format (default: both).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if any heavy GCP/Firebase/MCP SDK was imported or --max-ms was exceeded.",
    )
    parser.add_argument(
        "--max-ms",
        type=float,
        default=None,
        help="Optional cold-import latency ceiling in milliseconds (used with --check).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    result = profile_cold_import(target=args.target, max_ms=args.max_ms)

    if args.format in ("both", "json"):
        print(json.dumps(result, indent=2))
    if args.format == "both":
        print()
    if args.format in ("both", "markdown"):
        print(format_markdown_report(result))

    if args.check and not result["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
