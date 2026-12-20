"""Deterministic offline Sonic-Sky Golden Eval Flywheel for BAROGROOVE.

Evaluates the forge pipeline end-to-end with zero network calls across:
  - All 6 fixture meteorological scenarios x all 8 canonical themes
  - Key genre corridors
  - Controlled falling-vs-rising barometer pair at identical temperature

Run directly to print a compact Markdown + JSON scorecard:

    BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m tests.evals.eval_runner
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from backend.app.config import Settings  # noqa: E402
from backend.app.contracts import (  # noqa: E402
    THEME_IDS,
    Coordinates,
    ForgeRequest,
    Playlist,
    WeatherWindow,
)
from backend.app.forge.arc import (  # noqa: E402
    choose_shape,
    peak_shift_for,
    sample_curve,
    score_shapes,
    track_intensity,
)
from backend.app.forge.diversity import spread_report  # noqa: E402
from backend.app.forge.engine import PlaylistForge  # noqa: E402
from backend.app.lastfm.offline import OfflineOracle  # noqa: E402
from backend.app.sinks.m3u import M3USink  # noqa: E402
from backend.app.sky.fixtures import (  # noqa: E402
    BRUSSELS,
    SCENARIOS,
    FixtureWeatherSource,
    build_window,
)
from backend.app.sonic.themes import get_theme  # noqa: E402
from scripts.gen_a2ui_fixtures import FIXTURE_PATH, surface_fixtures_json  # noqa: E402

KEY_CORRIDORS: tuple[str, ...] = (
    "ambient",
    "krautrock",
    "drone",
    "spiritual-jazz",
    "indie-rock",
    "dub-techno",
)

EVAL_AT = datetime(2026, 10, 17, 17, 40, tzinfo=UTC)
BARO_EVAL_AT = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
EVAL_SEED = 42
EVAL_LENGTH = 12

_HPA_6H_NOTE_RE = re.compile(r"pressure\s+(?:fell|rose)\s+(\d+(?:\.\d+)?)\s*hPa\s+in\s+6h", re.IGNORECASE)
_HPA_MENTION_RE = re.compile(
    r"(?:(?:given up|dropped|fell|rose|up|down|gained|put on)\s+(\d+(?:\.\d+)?)\s*hPa"
    r"|(\d+(?:\.\d+)?)\s*hPa\s+(?:has come off|of build))",
    re.IGNORECASE,
)
_BPM_MENTION_RE = re.compile(r"(\d+)\s*BPM", re.IGNORECASE)


class _StaticWindowWeatherSource:
    """In-memory WeatherSource returning a single pre-built WeatherWindow."""

    def __init__(self, window: WeatherWindow) -> None:
        self._window = window

    async def window(self, coords: Coordinates, at: datetime | None = None) -> WeatherWindow:
        return self._window


@dataclass(frozen=True)
class BarometricDivergenceMetrics:
    themes_evaluated: int
    mean_valence_delta: float
    min_valence_delta: float
    mean_tempo_delta_bpm: float
    mean_arc_peak_shift: float
    mean_track_overlap: float
    falling_arc_shapes: list[str]
    rising_arc_shapes: list[str]


@dataclass(frozen=True)
class ArcSmoothnessMetrics:
    runs_evaluated: int
    mean_pearson_r: float
    min_pearson_r: float
    mean_adjacent_bpm_jump: float
    max_adjacent_bpm_jump: float


@dataclass(frozen=True)
class DiversityComplianceMetrics:
    runs_evaluated: int
    mean_nearest: float
    min_mean_nearest: float
    artist_cap_limit: int
    artist_cap_violations: int
    avoid_tag_violations: int


@dataclass(frozen=True)
class RationaleConsistencyMetrics:
    hpa_checks: int
    hpa_exact_matches: int
    hpa_consistency_rate: float
    hpa_max_discrepancy: float
    hpa_max_relative_error: float
    bpm_target_checks: int
    bpm_target_matches: int
    bpm_consistency_rate: float


@dataclass(frozen=True)
class SquallActivationMetrics:
    gale_precip_shape: str
    squall_score: float
    squall_activated: bool
    squall_pearson_r: float


@dataclass(frozen=True)
class DeterminismAndParityMetrics:
    seeded_determinism_pass: bool
    a2ui_fixture_parity_pass: bool


@dataclass(frozen=True)
class EvalScorecard:
    scenarios_count: int
    themes_count: int
    corridors_count: int
    total_forge_runs: int
    barometric_divergence: BarometricDivergenceMetrics
    arc_smoothness: ArcSmoothnessMetrics
    diversity_compliance: DiversityComplianceMetrics
    rationale_consistency: RationaleConsistencyMetrics
    squall_activation: SquallActivationMetrics
    determinism_and_parity: DeterminismAndParityMetrics

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2 or len(ys) != n:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    dx = [x - mx for x in xs]
    dy = [y - my for y in ys]
    denom = math.sqrt(sum(a * a for a in dx) * sum(b * b for b in dy))
    if denom <= 1e-12:
        return 0.0
    return sum(a * b for a, b in zip(dx, dy, strict=True)) / denom


def _peak_position_fraction(playlist: Playlist) -> float:
    if len(playlist.tracks) <= 1:
        return 0.0
    intensities = [track_intensity(st) for st in playlist.tracks]
    best_idx = max(range(len(intensities)), key=lambda idx: intensities[idx])
    return best_idx / (len(intensities) - 1)


def _track_bpms(playlist: Playlist) -> list[float]:
    bpms: list[float] = []
    for st in playlist.tracks:
        if st.track.estimated is not None:
            bpms.append(float(st.track.estimated.tempo_bpm))
        else:
            bpms.append(float(playlist.sonic_target.tempo_bpm))
    return bpms


def _make_controlled_barometer_windows() -> tuple[WeatherWindow, WeatherWindow]:
    """Falling vs rising barometer at bit-for-bit identical temperature, light, and cloud."""
    base = build_window("flat_grey", BRUSSELS, at=BARO_EVAL_AT)
    n = len(base.history)

    def _with_pressure(base_hpa: float, week_drift: float, ramp_6h: float) -> WeatherWindow:
        history = []
        for idx, obs in enumerate(base.history):
            frac = idx / max(1, n - 1)
            hours_from_end = (n - 1) - idx
            ramp = ramp_6h * max(0.0, 1.0 - hours_from_end / 6.0)
            pressure = round(base_hpa + week_drift * (frac - 0.5) + ramp, 2)
            history.append(obs.model_copy(update={"surface_pressure": pressure, "pressure_msl": pressure}))
        last_p = history[-1].surface_pressure
        now_obs = base.now.model_copy(update={"surface_pressure": last_p, "pressure_msl": last_p})
        return base.model_copy(update={"now": now_obs, "history": history})

    falling = _with_pressure(base_hpa=1008.0, week_drift=-6.0, ramp_6h=-10.0)
    rising = _with_pressure(base_hpa=1022.0, week_drift=6.0, ramp_6h=10.0)
    return falling, rising


def _make_gale_precip_window() -> WeatherWindow:
    """Controlled midday gale + heavy precipitation window to verify squall activation."""
    base = build_window("gusty_front", BRUSSELS, at=BARO_EVAL_AT)
    history = []
    n = len(base.history)
    for idx, obs in enumerate(base.history):
        hours_from_end = (n - 1) - idx
        # Steady-to-mild pressure so squall disturbance (gusts + heavy rain) dominates.
        pressure = round(1004.0 - 0.15 * max(0.0, 6.0 - hours_from_end), 2)
        if hours_from_end <= 6:
            gusts = 68.0 if idx % 2 == 0 else 28.0
            precip = 8.5
        else:
            gusts = obs.wind_gusts_10m
            precip = obs.precipitation
        history.append(
            obs.model_copy(
                update={
                    "surface_pressure": pressure,
                    "pressure_msl": pressure,
                    "wind_gusts_10m": gusts,
                    "precipitation": precip,
                }
            )
        )
    now_obs = history[-1]
    return base.model_copy(update={"now": now_obs, "history": history})


async def _run_eval_async() -> EvalScorecard:
    settings = Settings(environment="local", weather_offline=True)
    oracle = OfflineOracle()
    sinks = [M3USink()]

    # 1. Core matrix: all 6 fixture scenarios x all 8 canonical themes (corridor="any")
    #    plus key corridors on front_collapse & ridge_building x petrichor & golden_hour.
    playlists: list[Playlist] = []

    for scenario_key in SCENARIOS:
        forge = PlaylistForge(
            settings=settings,
            weather=FixtureWeatherSource(scenario=scenario_key),
            oracle=oracle,
            sinks=sinks,
            almanac=None,
        )
        for theme_id in THEME_IDS:
            res = await forge.forge(
                ForgeRequest(
                    coordinates=BRUSSELS,
                    theme_id=theme_id,
                    genre_id="any",
                    length=EVAL_LENGTH,
                    seed=EVAL_SEED,
                    at=EVAL_AT,
                )
            )
            playlists.append(res.playlist)

    corridor_scenarios = ("front_collapse", "ridge_building")
    corridor_themes = ("petrichor", "golden_hour")
    for scenario_key in corridor_scenarios:
        forge = PlaylistForge(
            settings=settings,
            weather=FixtureWeatherSource(scenario=scenario_key),
            oracle=oracle,
            sinks=sinks,
            almanac=None,
        )
        for theme_id in corridor_themes:
            for corridor_id in KEY_CORRIDORS:
                res = await forge.forge(
                    ForgeRequest(
                        coordinates=BRUSSELS,
                        theme_id=theme_id,
                        genre_id=corridor_id,
                        length=EVAL_LENGTH,
                        seed=EVAL_SEED,
                        at=EVAL_AT,
                    )
                )
                playlists.append(res.playlist)

    # 2. Barometric divergence: controlled falling vs rising at identical temperature
    falling_win, rising_win = _make_controlled_barometer_windows()
    falling_forge = PlaylistForge(
        settings=settings,
        weather=_StaticWindowWeatherSource(falling_win),
        oracle=oracle,
        sinks=sinks,
        almanac=None,
    )
    rising_forge = PlaylistForge(
        settings=settings,
        weather=_StaticWindowWeatherSource(rising_win),
        oracle=oracle,
        sinks=sinks,
        almanac=None,
    )

    valence_deltas: list[float] = []
    tempo_deltas: list[float] = []
    peak_shifts: list[float] = []
    overlaps: list[float] = []
    falling_shapes: set[str] = set()
    rising_shapes: set[str] = set()

    for theme_id in THEME_IDS:
        req = ForgeRequest(
            coordinates=BRUSSELS,
            theme_id=theme_id,
            genre_id="any",
            length=EVAL_LENGTH,
            seed=EVAL_SEED,
            at=BARO_EVAL_AT,
        )
        f_pl = (await falling_forge.forge(req)).playlist
        r_pl = (await rising_forge.forge(req)).playlist

        valence_deltas.append(r_pl.sonic_target.valence - f_pl.sonic_target.valence)
        tempo_deltas.append(r_pl.sonic_target.tempo_bpm - f_pl.sonic_target.tempo_bpm)
        peak_shifts.append(_peak_position_fraction(r_pl) - _peak_position_fraction(f_pl))

        f_keys = {st.track.key for st in f_pl.tracks}
        r_keys = {st.track.key for st in r_pl.tracks}
        denom = max(1, len(f_keys | r_keys))
        overlaps.append(len(f_keys & r_keys) / denom)

        falling_shapes.add(choose_shape(f_pl.sky)[0].id)
        rising_shapes.add(choose_shape(r_pl.sky)[0].id)

    baro_metrics = BarometricDivergenceMetrics(
        themes_evaluated=len(THEME_IDS),
        mean_valence_delta=round(sum(valence_deltas) / len(valence_deltas), 4),
        min_valence_delta=round(min(valence_deltas), 4),
        mean_tempo_delta_bpm=round(sum(tempo_deltas) / len(tempo_deltas), 2),
        mean_arc_peak_shift=round(sum(peak_shifts) / len(peak_shifts), 4),
        mean_track_overlap=round(sum(overlaps) / len(overlaps), 4),
        falling_arc_shapes=sorted(falling_shapes),
        rising_arc_shapes=sorted(rising_shapes),
    )

    # 3. Arc adherence & adjacent BPM smoothness, Diversity & compliance, Rationale consistency
    pearsons: list[float] = []
    all_bpm_jumps: list[float] = []
    mean_nearests: list[float] = []
    artist_cap_violations = 0
    avoid_tag_violations = 0

    hpa_checks = 0
    hpa_exact_matches = 0
    hpa_max_discrepancy = 0.0
    hpa_max_relative_error = 0.0
    bpm_target_checks = 0
    bpm_target_matches = 0

    for pl in playlists:
        shape, _ = choose_shape(pl.sky)
        shift = peak_shift_for(pl.sky, shape)
        curve = sample_curve(shape, len(pl.tracks), peak_shift=shift)
        realized = [track_intensity(st) for st in pl.tracks]
        pearsons.append(_pearson(realized, curve))

        bpms = _track_bpms(pl)
        for a, b in zip(bpms, bpms[1:], strict=False):
            all_bpm_jumps.append(abs(b - a))

        theme = get_theme(pl.theme_id)
        report = spread_report(pl.tracks, theme=theme)
        mean_nearests.append(report["mean_nearest"])

        artist_counts = Counter(st.track.artist.strip().lower() for st in pl.tracks)
        if artist_counts and max(artist_counts.values()) > settings.max_tracks_per_artist:
            artist_cap_violations += 1

        avoid = {tag.strip().lower() for tag in theme.avoid_tags}
        for st in pl.tracks:
            track_tags = {tag.strip().lower() for tag in st.track.tags}
            if track_tags & avoid:
                avoid_tag_violations += 1

        # Rationale numeric consistency vs sky.notes
        sky_hpa: float | None = None
        for note in pl.sky.notes:
            match = _HPA_6H_NOTE_RE.search(note)
            if match:
                sky_hpa = float(match.group(1))
                break

        if sky_hpa is not None:
            rationale_text = " ".join([pl.rationale.body, *pl.rationale.sonic_moves])
            mentioned = [
                float(m.group(1) or m.group(2))
                for m in _HPA_MENTION_RE.finditer(rationale_text)
                if (m.group(1) or m.group(2))
            ]
            if mentioned:
                hpa_checks += 1
                worst = max(abs(val - sky_hpa) for val in mentioned)
                rel_err = worst / max(sky_hpa, 1e-6)
                hpa_max_discrepancy = max(hpa_max_discrepancy, worst)
                hpa_max_relative_error = max(hpa_max_relative_error, rel_err)
                if rel_err < 0.05:
                    hpa_exact_matches += 1

        target_bpm = round(pl.sonic_target.tempo_bpm)
        headline_bpms = [int(m.group(1)) for m in _BPM_MENTION_RE.finditer(pl.rationale.headline)]
        if headline_bpms:
            bpm_target_checks += 1
            if any(abs(b - target_bpm) <= 1 for b in headline_bpms):
                bpm_target_matches += 1

    arc_metrics = ArcSmoothnessMetrics(
        runs_evaluated=len(playlists),
        mean_pearson_r=round(sum(pearsons) / max(1, len(pearsons)), 4),
        min_pearson_r=round(min(pearsons) if pearsons else 0.0, 4),
        mean_adjacent_bpm_jump=round(sum(all_bpm_jumps) / max(1, len(all_bpm_jumps)), 2),
        max_adjacent_bpm_jump=round(max(all_bpm_jumps) if all_bpm_jumps else 0.0, 2),
    )

    diversity_metrics = DiversityComplianceMetrics(
        runs_evaluated=len(playlists),
        mean_nearest=round(sum(mean_nearests) / max(1, len(mean_nearests)), 4),
        min_mean_nearest=round(min(mean_nearests) if mean_nearests else 0.0, 4),
        artist_cap_limit=settings.max_tracks_per_artist,
        artist_cap_violations=artist_cap_violations,
        avoid_tag_violations=avoid_tag_violations,
    )

    rationale_metrics = RationaleConsistencyMetrics(
        hpa_checks=hpa_checks,
        hpa_exact_matches=hpa_exact_matches,
        hpa_consistency_rate=round(hpa_exact_matches / max(1, hpa_checks), 4),
        hpa_max_discrepancy=round(hpa_max_discrepancy, 3),
        hpa_max_relative_error=round(hpa_max_relative_error, 4),
        bpm_target_checks=bpm_target_checks,
        bpm_target_matches=bpm_target_matches,
        bpm_consistency_rate=round(bpm_target_matches / max(1, bpm_target_checks), 4),
    )

    # 3b. Squall activation on gale + heavy precipitation scenario
    squall_win = _make_gale_precip_window()
    squall_forge = PlaylistForge(
        settings=settings,
        weather=_StaticWindowWeatherSource(squall_win),
        oracle=oracle,
        sinks=sinks,
        almanac=None,
    )
    squall_pl = (
        await squall_forge.forge(
            ForgeRequest(
                coordinates=BRUSSELS,
                theme_id="petrichor",
                genre_id="any",
                length=EVAL_LENGTH,
                seed=EVAL_SEED,
                at=BARO_EVAL_AT,
            )
        )
    ).playlist
    squall_shape, _ = choose_shape(squall_pl.sky)
    squall_scores = score_shapes(squall_pl.sky)
    squall_shift = peak_shift_for(squall_pl.sky, squall_shape)
    squall_curve = sample_curve(squall_shape, len(squall_pl.tracks), peak_shift=squall_shift)
    squall_realized = [track_intensity(st) for st in squall_pl.tracks]
    squall_metrics = SquallActivationMetrics(
        gale_precip_shape=squall_shape.id,
        squall_score=round(squall_scores.get("squall", 0.0), 4),
        squall_activated=(squall_shape.id == "squall"),
        squall_pearson_r=round(_pearson(squall_realized, squall_curve), 4),
    )

    # 4. Seeded forge determinism & A2UI surface fixture parity
    det_forge = PlaylistForge(
        settings=settings,
        weather=FixtureWeatherSource(scenario="front_collapse"),
        oracle=oracle,
        sinks=sinks,
        almanac=None,
    )
    det_req = ForgeRequest(
        coordinates=BRUSSELS,
        theme_id="petrichor",
        genre_id="ambient",
        length=EVAL_LENGTH,
        seed=1337,
        at=EVAL_AT,
    )
    run_a = (await det_forge.forge(det_req)).playlist
    run_b = (await det_forge.forge(det_req)).playlist
    seeded_det_ok = (
        run_a.id == run_b.id
        and [st.track.key for st in run_a.tracks] == [st.track.key for st in run_b.tracks]
        and [st.score for st in run_a.tracks] == [st.score for st in run_b.tracks]
        and [st.role for st in run_a.tracks] == [st.role for st in run_b.tracks]
        and run_a.rationale.headline == run_b.rationale.headline
        and run_a.rationale.body == run_b.rationale.body
    )

    a2ui_parity_ok = (
        FIXTURE_PATH.is_file() and FIXTURE_PATH.read_text(encoding="utf-8") == surface_fixtures_json()
    )

    det_metrics = DeterminismAndParityMetrics(
        seeded_determinism_pass=seeded_det_ok,
        a2ui_fixture_parity_pass=a2ui_parity_ok,
    )

    return EvalScorecard(
        scenarios_count=len(SCENARIOS),
        themes_count=len(THEME_IDS),
        corridors_count=len(KEY_CORRIDORS),
        total_forge_runs=len(playlists) + 2 * len(THEME_IDS) + 3,
        barometric_divergence=baro_metrics,
        arc_smoothness=arc_metrics,
        diversity_compliance=diversity_metrics,
        rationale_consistency=rationale_metrics,
        squall_activation=squall_metrics,
        determinism_and_parity=det_metrics,
    )


def run_eval_scorecard() -> EvalScorecard:
    """Synchronous entry point for tests and CLI."""
    return asyncio.run(_run_eval_async())


def format_markdown_scorecard(card: EvalScorecard) -> str:
    b = card.barometric_divergence
    a = card.arc_smoothness
    d = card.diversity_compliance
    r = card.rationale_consistency
    s = card.squall_activation
    p = card.determinism_and_parity
    lines = [
        "# BAROGROOVE Offline Sonic-Sky Golden Eval Scorecard",
        "",
        f"- **Matrix**: {card.scenarios_count} scenarios x {card.themes_count} themes + {card.corridors_count} key corridors ({card.total_forge_runs} total offline forges)",
        "",
        "| Dimension | Metric | Value |",
        "| :--- | :--- | ---: |",
        f"| 1. Barometric Divergence (same temp) | Mean valence delta (rising - falling) | {b.mean_valence_delta:+.4f} |",
        f"| 1. Barometric Divergence (same temp) | Mean tempo delta (BPM) | {b.mean_tempo_delta_bpm:+.2f} |",
        f"| 1. Barometric Divergence (same temp) | Mean arc peak shift (rising - falling) | {b.mean_arc_peak_shift:+.4f} |",
        f"| 1. Barometric Divergence (same temp) | Mean track overlap ratio | {b.mean_track_overlap:.4f} |",
        f"| 2. Arc & Smoothness | Mean Pearson r vs sample_curve | {a.mean_pearson_r:.4f} |",
        f"| 2. Arc & Smoothness | Min Pearson r | {a.min_pearson_r:.4f} |",
        f"| 2. Arc & Smoothness | Mean adjacent BPM jump | {a.mean_adjacent_bpm_jump:.2f} |",
        f"| 2. Arc & Smoothness | Max adjacent BPM jump | {a.max_adjacent_bpm_jump:.2f} |",
        f"| 3. Diversity & Compliance | Mean nearest sonic distance | {d.mean_nearest:.4f} |",
        f"| 3. Diversity & Compliance | Artist cap violations (cap={d.artist_cap_limit}) | {d.artist_cap_violations} |",
        f"| 3. Diversity & Compliance | Avoid-tag violations | {d.avoid_tag_violations} |",
        f"| 4. Rationale Consistency | 6h hPa accuracy (<5% rel error) | {r.hpa_consistency_rate:.2%} ({r.hpa_exact_matches}/{r.hpa_checks}) |",
        f"| 4. Rationale Consistency | Max hPa discrepancy vs sky.notes | {r.hpa_max_discrepancy:.3f} hPa ({r.hpa_max_relative_error:.2%}) |",
        f"| 4. Rationale Consistency | Headline BPM target match rate | {r.bpm_consistency_rate:.2%} ({r.bpm_target_matches}/{r.bpm_target_checks}) |",
        f"| 5. Squall Activation (gale + precip) | Selected arc shape (score={s.squall_score:.3f}, r={s.squall_pearson_r:.3f}) | {s.gale_precip_shape} ({'PASS' if s.squall_activated else 'FAIL'}) |",
        f"| 6. Determinism & A2UI Parity | Seeded forge determinism | {'PASS' if p.seeded_determinism_pass else 'FAIL'} |",
        f"| 6. Determinism & A2UI Parity | A2UI surface fixture parity | {'PASS' if p.a2ui_fixture_parity_pass else 'FAIL'} |",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run BAROGROOVE offline Sonic-Sky golden eval flywheel.")
    parser.add_argument(
        "--format",
        choices=("both", "markdown", "json"),
        default="both",
        help="Output format for the scorecard (default: both).",
    )
    args = parser.parse_args(argv)

    # Keep stdout clean for machine-readable JSON + Markdown output.
    logging.disable(logging.CRITICAL)
    try:
        card = run_eval_scorecard()
    finally:
        logging.disable(logging.NOTSET)

    if args.format in ("both", "markdown"):
        print(format_markdown_scorecard(card))
    if args.format == "both":
        print("\n```json")
        print(json.dumps(card.to_dict(), indent=2, sort_keys=True))
        print("```")
    elif args.format == "json":
        print(json.dumps(card.to_dict(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
