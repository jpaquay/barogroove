"""Offline-capable Flutter Web bundle analyzer (CanvasKit vs. Skwasm, Gzip-6 vs. Brotli-11).

Evaluates transfer sizes against the budgets documented in ``docs/PERFORMANCE.md``
(target: ``>= 25%`` transfer reduction for Skwasm + Brotli vs. CanvasKit + Gzip-6).
Uses zero network calls and degrades gracefully when the optional ``brotli`` Python
package is not installed (no extra dependency required).

Usage::

    BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.benchmark_web_bundle --fixture
    BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.benchmark_web_bundle --build-dir frontend/build/web
    BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.benchmark_web_bundle --fixture --format json
"""

from __future__ import annotations

import argparse
import gzip
import importlib
import json
import sys
from pathlib import Path
from typing import Any

# Ensure repo root is importable when invoked as `python scripts/benchmark_web_bundle.py`.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

DEFAULT_TARGET_REDUCTION_PCT: float = 25.0

#: Core initial-boot Flutter Web artifacts grouped by rendering backend.
_SHARED_BOOT_FILES: tuple[str, ...] = (
    "index.html",
    "flutter_bootstrap.js",
)
_CANVASKIT_FILES: tuple[str, ...] = (
    "main.dart.js",
    "canvaskit/canvaskit.js",
    "canvaskit/canvaskit.wasm",
)
_SKWASM_FILES: tuple[str, ...] = (
    "main.dart.wasm",
    "main.dart.mjs",
    "canvaskit/skwasm.js",
    "canvaskit/skwasm.worker.js",
    "canvaskit/skwasm.wasm",
)

#: Deterministic synthetic Flutter Web release manifest for CI/offline runs.
_FIXTURE_MANIFEST: dict[str, list[dict[str, Any]]] = {
    "canvaskit": [
        {"path": "index.html", "raw_bytes": 4_820, "gzip_6_bytes": 1_940, "brotli_11_bytes": 1_520},
        {
            "path": "flutter_bootstrap.js",
            "raw_bytes": 12_400,
            "gzip_6_bytes": 4_310,
            "brotli_11_bytes": 3_620,
        },
        {"path": "main.dart.js", "raw_bytes": 2_940_000, "gzip_6_bytes": 812_000, "brotli_11_bytes": 642_000},
        {
            "path": "canvaskit/canvaskit.js",
            "raw_bytes": 88_500,
            "gzip_6_bytes": 26_400,
            "brotli_11_bytes": 21_800,
        },
        {
            "path": "canvaskit/canvaskit.wasm",
            "raw_bytes": 7_210_000,
            "gzip_6_bytes": 2_680_000,
            "brotli_11_bytes": 2_090_000,
        },
    ],
    "skwasm": [
        {"path": "index.html", "raw_bytes": 4_820, "gzip_6_bytes": 1_940, "brotli_11_bytes": 1_520},
        {
            "path": "flutter_bootstrap.js",
            "raw_bytes": 12_400,
            "gzip_6_bytes": 4_310,
            "brotli_11_bytes": 3_620,
        },
        {
            "path": "main.dart.wasm",
            "raw_bytes": 2_180_000,
            "gzip_6_bytes": 784_000,
            "brotli_11_bytes": 618_000,
        },
        {"path": "main.dart.mjs", "raw_bytes": 42_600, "gzip_6_bytes": 12_900, "brotli_11_bytes": 10_400},
        {
            "path": "canvaskit/skwasm.js",
            "raw_bytes": 64_200,
            "gzip_6_bytes": 19_800,
            "brotli_11_bytes": 16_100,
        },
        {
            "path": "canvaskit/skwasm.worker.js",
            "raw_bytes": 4_100,
            "gzip_6_bytes": 1_650,
            "brotli_11_bytes": 1_320,
        },
        {
            "path": "canvaskit/skwasm.wasm",
            "raw_bytes": 3_780_000,
            "gzip_6_bytes": 1_420_000,
            "brotli_11_bytes": 1_110_000,
        },
    ],
}

_PERFORMANCE_BUDGETS: dict[str, int | float] = {
    "transfer_reduction_target_pct": DEFAULT_TARGET_REDUCTION_PCT,
    "fcp_desktop_ms": 1800,
    "fcp_mobile_ms": 3000,
    "lcp_desktop_ms": 2500,
    "first_flutter_frame_desktop_ms": 2200,
    "frame_p95_ms": 16.6,
}


def _try_import_brotli() -> Any | None:
    """Attempt to import the optional ``brotli`` module without failing if absent."""
    try:
        return importlib.import_module("brotli")
    except ModuleNotFoundError:
        return None


def _reduction_pct(baseline_bytes: int, candidate_bytes: int | None) -> float | None:
    if candidate_bytes is None or baseline_bytes <= 0:
        return None
    return round(((baseline_bytes - candidate_bytes) / baseline_bytes) * 100.0, 2)


def _status_for_reduction(
    reduction_pct: float | None,
    *,
    target_pct: float,
    is_baseline: bool = False,
) -> str:
    if is_baseline:
        return "BASELINE"
    if reduction_pct is None:
        return "WARN"
    return "PASS" if reduction_pct >= target_pct else "WARN"


def _build_variant_summary(
    name: str,
    files: list[dict[str, Any]],
    *,
    baseline_gzip_bytes: int,
    target_reduction_pct: float,
    is_baseline: bool = False,
) -> dict[str, Any]:
    raw_total = sum(int(f["raw_bytes"]) for f in files)
    gzip_total = sum(int(f["gzip_6_bytes"]) for f in files)
    brotli_values = [f["brotli_11_bytes"] for f in files]
    brotli_total: int | None = (
        sum(int(v) for v in brotli_values)
        if brotli_values and all(v is not None for v in brotli_values)
        else None
    )

    gzip_reduction = 0.0 if is_baseline else _reduction_pct(baseline_gzip_bytes, gzip_total)
    brotli_reduction = _reduction_pct(baseline_gzip_bytes, brotli_total)

    best_reduction: float | None
    if is_baseline:
        best_reduction = 0.0
    elif brotli_reduction is not None and gzip_reduction is not None:
        best_reduction = max(gzip_reduction, brotli_reduction)
    else:
        best_reduction = brotli_reduction if brotli_reduction is not None else gzip_reduction

    return {
        "name": name,
        "raw_bytes": raw_total,
        "gzip_6_bytes": gzip_total,
        "brotli_11_bytes": brotli_total,
        "gzip_reduction_vs_baseline_pct": gzip_reduction,
        "brotli_reduction_vs_baseline_pct": brotli_reduction,
        "budget_status": _status_for_reduction(
            best_reduction,
            target_pct=target_reduction_pct,
            is_baseline=is_baseline,
        ),
        "file_count": len(files),
        "files": files,
    }


def analyze_fixture(
    *,
    target_reduction_pct: float = DEFAULT_TARGET_REDUCTION_PCT,
) -> dict[str, Any]:
    """Build a deterministic benchmark report from the synthetic CanvasKit + Skwasm manifest."""
    brotli_pkg_available = _try_import_brotli() is not None
    canvaskit_files = [dict(item) for item in _FIXTURE_MANIFEST["canvaskit"]]
    skwasm_files = [dict(item) for item in _FIXTURE_MANIFEST["skwasm"]]

    baseline_gzip = sum(int(f["gzip_6_bytes"]) for f in canvaskit_files)
    variants = [
        _build_variant_summary(
            "CanvasKit (Baseline)",
            canvaskit_files,
            baseline_gzip_bytes=baseline_gzip,
            target_reduction_pct=target_reduction_pct,
            is_baseline=True,
        ),
        _build_variant_summary(
            "Skwasm (Target)",
            skwasm_files,
            baseline_gzip_bytes=baseline_gzip,
            target_reduction_pct=target_reduction_pct,
        ),
    ]

    skwasm_status = variants[1]["budget_status"]
    notes = [
        "Using deterministic synthetic CanvasKit + Skwasm manifest (--fixture); no build/web artifacts were read.",
    ]
    if not brotli_pkg_available:
        notes.append(
            "Optional `brotli` package is not installed; fixture uses synthetic reference Brotli-11 byte counts."
        )

    budgets = dict(_PERFORMANCE_BUDGETS)
    budgets["transfer_reduction_target_pct"] = target_reduction_pct

    return {
        "schema_version": "1.0.0",
        "mode": "fixture",
        "source": "synthetic:canvaskit-skwasm-v1",
        "target_reduction_pct": target_reduction_pct,
        "brotli_package_available": brotli_pkg_available,
        "brotli_source": "synthetic_fixture",
        "notes": notes,
        "baseline": {
            "variant": "CanvasKit + Gzip-6",
            "transfer_bytes": baseline_gzip,
        },
        "variants": variants,
        "summary_status": "PASS" if skwasm_status == "PASS" else "WARN",
        "performance_budgets": budgets,
    }


def _measure_file(
    build_dir: Path,
    rel_path: str,
    *,
    brotli_module: Any | None,
) -> tuple[dict[str, Any], str]:
    target = build_dir / rel_path
    data = target.read_bytes()
    raw_bytes = len(data)
    gzip_6_bytes = len(gzip.compress(data, compresslevel=6))

    sidecar_br = Path(f"{target}.br")
    if sidecar_br.is_file():
        return (
            {
                "path": rel_path,
                "raw_bytes": raw_bytes,
                "gzip_6_bytes": gzip_6_bytes,
                "brotli_11_bytes": sidecar_br.stat().st_size,
            },
            "sidecar_br",
        )
    if brotli_module is not None:
        compressed = brotli_module.compress(data, quality=11)
        return (
            {
                "path": rel_path,
                "raw_bytes": raw_bytes,
                "gzip_6_bytes": gzip_6_bytes,
                "brotli_11_bytes": len(compressed),
            },
            "brotli_pkg",
        )
    return (
        {
            "path": rel_path,
            "raw_bytes": raw_bytes,
            "gzip_6_bytes": gzip_6_bytes,
            "brotli_11_bytes": None,
        },
        "unavailable",
    )


def _collect_variant_files(
    build_dir: Path,
    rel_paths: tuple[str, ...],
    *,
    brotli_module: Any | None,
) -> tuple[list[dict[str, Any]], set[str]]:
    entries: list[dict[str, Any]] = []
    sources: set[str] = set()
    for rel in rel_paths:
        if (build_dir / rel).is_file():
            entry, src = _measure_file(build_dir, rel, brotli_module=brotli_module)
            entries.append(entry)
            sources.add(src)
    return entries, sources


def analyze_build_dir(
    build_dir: Path,
    *,
    brotli_module: Any | None = None,
    target_reduction_pct: float = DEFAULT_TARGET_REDUCTION_PCT,
) -> dict[str, Any]:
    """Walk a real Flutter Web ``build/web`` directory and measure bundle transfer sizes."""
    resolved_dir = build_dir.resolve()
    if not resolved_dir.is_dir():
        raise FileNotFoundError(
            f"Build directory not found: {build_dir}. Run `flutter build web` or pass `--fixture`."
        )

    active_brotli = _try_import_brotli() if brotli_module is None else brotli_module
    brotli_pkg_available = active_brotli is not None

    canvaskit_entries, ck_sources = _collect_variant_files(
        resolved_dir,
        _SHARED_BOOT_FILES + _CANVASKIT_FILES,
        brotli_module=active_brotli,
    )
    skwasm_entries, sk_sources = _collect_variant_files(
        resolved_dir,
        _SHARED_BOOT_FILES + _SKWASM_FILES,
        brotli_module=active_brotli,
    )

    if not canvaskit_entries and not skwasm_entries:
        raise FileNotFoundError(
            f"No Flutter Web bundle artifacts found under {build_dir}. Pass `--fixture` for offline evaluation."
        )

    all_sources = ck_sources | sk_sources
    if "brotli_pkg" in all_sources and "sidecar_br" not in all_sources and "unavailable" not in all_sources:
        brotli_source = "brotli_pkg"
    elif "sidecar_br" in all_sources and "unavailable" not in all_sources:
        brotli_source = "sidecar_br"
    elif "unavailable" in all_sources and len(all_sources) == 1:
        brotli_source = "unavailable"
    else:
        brotli_source = "mixed"

    baseline_gzip = sum(int(f["gzip_6_bytes"]) for f in canvaskit_entries)
    variants: list[dict[str, Any]] = []
    if canvaskit_entries:
        variants.append(
            _build_variant_summary(
                "CanvasKit (Baseline)",
                canvaskit_entries,
                baseline_gzip_bytes=baseline_gzip,
                target_reduction_pct=target_reduction_pct,
                is_baseline=True,
            )
        )
    if skwasm_entries:
        variants.append(
            _build_variant_summary(
                "Skwasm (Target)",
                skwasm_entries,
                baseline_gzip_bytes=baseline_gzip,
                target_reduction_pct=target_reduction_pct,
            )
        )

    notes: list[str] = []
    if "unavailable" in all_sources:
        notes.append(
            "Optional `brotli` package is not installed and `.br` sidecar files were absent; "
            "Brotli-11 byte counts were skipped (None)."
        )
    if not skwasm_entries:
        notes.append(
            "No Skwasm artifacts (`main.dart.wasm`, `canvaskit/skwasm.wasm`) found; "
            "run `flutter build web --wasm --release` to benchmark Skwasm."
        )
    if not canvaskit_entries:
        notes.append(
            "No CanvasKit baseline artifacts (`main.dart.js`, `canvaskit/canvaskit.wasm`) found; "
            "reduction percentages vs. CanvasKit+Gzip-6 are unavailable."
        )

    target_statuses = [v["budget_status"] for v in variants if v["budget_status"] != "BASELINE"]
    summary_status = "PASS" if target_statuses and all(s == "PASS" for s in target_statuses) else "WARN"

    budgets = dict(_PERFORMANCE_BUDGETS)
    budgets["transfer_reduction_target_pct"] = target_reduction_pct

    return {
        "schema_version": "1.0.0",
        "mode": "build_dir",
        "source": str(build_dir),
        "target_reduction_pct": target_reduction_pct,
        "brotli_package_available": brotli_pkg_available,
        "brotli_source": brotli_source,
        "notes": notes,
        "baseline": {
            "variant": "CanvasKit + Gzip-6",
            "transfer_bytes": baseline_gzip,
        },
        "variants": variants,
        "summary_status": summary_status,
        "performance_budgets": budgets,
    }


def _fmt_bytes(value: int | None) -> str:
    if value is None:
        return "n/a (skipped)"
    return f"{value:,} B"


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}%" if value != 0 else "0.00%"


def format_markdown_report(result: dict[str, Any]) -> str:
    """Render a Markdown summary table comparing bundle transfer sizes against budgets."""
    target_pct = float(result["target_reduction_pct"])
    lines: list[str] = [
        "### Flutter Web Bundle Benchmark (CanvasKit vs. Skwasm)",
        "",
        f"- **Mode**: `{result['mode']}` (`{result['source']}`)",
        f"- **Baseline**: `{result['baseline']['variant']}` ({result['baseline']['transfer_bytes']:,} B)",
        f"- **Brotli source**: `{result['brotli_source']}`",
        f"- **Target budget**: `>= {target_pct:.1f}%` transfer reduction vs. CanvasKit + Gzip-6",
        f"- **Summary status**: `{result['summary_status']}`",
        "",
        f"| Variant | Raw Bytes | Gzip-6 Bytes | Brotli-11 Bytes | Gzip vs Baseline | Brotli vs Baseline | Status (>= {target_pct:.1f}%) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for variant in result["variants"]:
        lines.append(
            "| {name} | {raw} | {gz} | {br} | {gz_pct} | {br_pct} | {status} |".format(
                name=variant["name"],
                raw=_fmt_bytes(variant["raw_bytes"]),
                gz=_fmt_bytes(variant["gzip_6_bytes"]),
                br=_fmt_bytes(variant["brotli_11_bytes"]),
                gz_pct=_fmt_pct(variant["gzip_reduction_vs_baseline_pct"]),
                br_pct=_fmt_pct(variant["brotli_reduction_vs_baseline_pct"]),
                status=variant["budget_status"],
            )
        )
    notes = result.get("notes") or []
    if notes:
        lines.append("")
        lines.append("**Notes:**")
        for note in notes:
            lines.append(f"- {note}")
    return "\n".join(lines)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze Flutter Web CanvasKit vs. Skwasm bundle sizes (raw, Gzip-6, Brotli-11)."
    )
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument(
        "--fixture",
        action="store_true",
        help="Use a deterministic synthetic CanvasKit + Skwasm manifest (offline CI mode).",
    )
    source_group.add_argument(
        "--build-dir",
        type=Path,
        default=None,
        help="Path to a built Flutter Web output directory (e.g. frontend/build/web).",
    )
    parser.add_argument(
        "--format",
        choices=("both", "json", "markdown"),
        default="both",
        help="Output format (default: both).",
    )
    parser.add_argument(
        "--target-reduction-pct",
        type=float,
        default=DEFAULT_TARGET_REDUCTION_PCT,
        help="Transfer-size reduction target percentage vs. CanvasKit + Gzip-6 (default: 25.0).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if the summary budget status is not PASS.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    if args.fixture:
        result = analyze_fixture(target_reduction_pct=args.target_reduction_pct)
    else:
        build_dir = args.build_dir if args.build_dir is not None else Path("frontend/build/web")
        try:
            result = analyze_build_dir(build_dir, target_reduction_pct=args.target_reduction_pct)
        except FileNotFoundError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    if args.format in ("both", "json"):
        print(json.dumps(result, indent=2))
    if args.format == "both":
        print()
    if args.format in ("both", "markdown"):
        print(format_markdown_report(result))

    if args.strict and result["summary_status"] != "PASS":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
