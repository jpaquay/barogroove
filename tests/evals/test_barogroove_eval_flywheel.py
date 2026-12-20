"""Zero-network CI gate for the BAROGROOVE Sonic-Sky Golden Eval Flywheel.

Assertions are calibrated to pass cleanly against current ``master`` while
recording baseline metrics in the scorecard so Wave 2/3 can ratchet thresholds
upward without blind spots.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from tests.evals.eval_runner import (
    EvalScorecard,
    format_markdown_scorecard,
    run_eval_scorecard,
)


@pytest.fixture(scope="module")
def scorecard() -> EvalScorecard:
    return run_eval_scorecard()


def test_barometric_divergence_same_temperature(scorecard: EvalScorecard) -> None:
    """Falling vs rising glass at the same temperature must produce distinct skies & arcs."""
    baro = scorecard.barometric_divergence
    assert baro.themes_evaluated == 8
    # Rising pressure lifts valence and shifts the intensity peak later than falling pressure.
    assert baro.mean_valence_delta > 0.05, f"expected rising > falling valence, got {baro.mean_valence_delta}"
    assert baro.min_valence_delta > 0.0, (
        f"every theme should diverge on valence, got {baro.min_valence_delta}"
    )
    assert baro.mean_tempo_delta_bpm > 0.0, f"expected rising > falling BPM, got {baro.mean_tempo_delta_bpm}"
    assert baro.mean_arc_peak_shift > 0.25, (
        f"expected rising peak later than falling peak, got {baro.mean_arc_peak_shift}"
    )
    assert baro.falling_arc_shapes == ["collapse"]
    assert baro.rising_arc_shapes == ["ridge"]
    assert baro.mean_track_overlap < 0.85


def test_arc_adherence_and_bpm_smoothness(scorecard: EvalScorecard) -> None:
    """Realized track intensities should follow the sky-chosen curve with bounded BPM jumps."""
    arc = scorecard.arc_smoothness
    assert arc.runs_evaluated >= 48
    assert arc.mean_pearson_r >= 0.70, f"arc adherence too low: {arc.mean_pearson_r}"
    assert arc.min_pearson_r >= 0.20, f"worst-case arc adherence too low: {arc.min_pearson_r}"
    assert arc.mean_adjacent_bpm_jump <= 25.0, f"mean BPM jump too rough: {arc.mean_adjacent_bpm_jump}"


def test_diversity_spread_artist_cap_and_zero_avoid_tags(scorecard: EvalScorecard) -> None:
    """MMR spread, artist cap, and theme avoid_tags must hold across the entire matrix."""
    div = scorecard.diversity_compliance
    assert div.runs_evaluated >= 48
    assert div.mean_nearest >= 0.05, f"playlist diversity collapsed: {div.mean_nearest}"
    assert div.artist_cap_violations == 0, f"artist cap violated in {div.artist_cap_violations} runs"
    assert div.avoid_tag_violations == 0, f"avoid_tags leaked in {div.avoid_tag_violations} tracks"


def test_rationale_numeric_consistency_reported(scorecard: EvalScorecard) -> None:
    """Rationale consistency vs sky.notes is measured and reported (strict gate in Wave 3)."""
    rat = scorecard.rationale_consistency
    assert rat.hpa_checks > 0
    assert 0.0 <= rat.hpa_consistency_rate <= 1.0
    assert rat.hpa_max_discrepancy >= 0.0
    assert rat.bpm_target_checks > 0
    assert rat.bpm_consistency_rate >= 0.90


def test_seeded_determinism_and_a2ui_fixture_parity(scorecard: EvalScorecard) -> None:
    """Seeded forges are byte-reproducible and A2UI fixtures match the live builders."""
    det = scorecard.determinism_and_parity
    assert det.seeded_determinism_pass is True
    assert det.a2ui_fixture_parity_pass is True


def test_eval_runner_cli_outputs_valid_json_and_markdown(scorecard: EvalScorecard) -> None:
    """CLI exits 0 and emits parseable JSON and Markdown scorecard."""
    md = format_markdown_scorecard(scorecard)
    assert "BAROGROOVE Offline Sonic-Sky Golden Eval Scorecard" in md
    assert "Barometric Divergence" in md

    proc = subprocess.run(
        [sys.executable, "-m", "tests.evals.eval_runner", "--format", "json"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["scenarios_count"] == 6
    assert payload["themes_count"] == 8
    assert payload["determinism_and_parity"]["seeded_determinism_pass"] is True
    assert payload["determinism_and_parity"]["a2ui_fixture_parity_pass"] is True
