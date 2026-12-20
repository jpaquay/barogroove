"""Zero-network CI gate for the BAROGROOVE Sonic-Sky Golden Eval Flywheel.

Enforces Wave 3 ratcheted quality gates across barometric divergence, 2-opt
arc/BPM smoothness, squall activation on gale/precip skies, rationale inverse-
scale accuracy (<5% relative error vs ``sky.notes``), determinism/A2UI parity,
and end-to-end offline route smoke checks.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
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
    """Realized track intensities follow the sky-chosen curve with 2-opt BPM continuity."""
    arc = scorecard.arc_smoothness
    assert arc.runs_evaluated >= 48
    assert arc.mean_pearson_r >= 0.85, f"arc adherence too low: {arc.mean_pearson_r}"
    assert arc.min_pearson_r >= 0.45, f"worst-case arc adherence too low: {arc.min_pearson_r}"
    assert arc.mean_adjacent_bpm_jump <= 12.0, (
        f"2-opt continuity BPM jump too rough: {arc.mean_adjacent_bpm_jump}"
    )
    assert arc.max_adjacent_bpm_jump <= 45.0, (
        f"worst-case adjacent BPM jump too rough: {arc.max_adjacent_bpm_jump}"
    )


def test_squall_activation_on_gale_precip(scorecard: EvalScorecard) -> None:
    """Gale-force gusts + heavy precipitation must activate the double-peaked squall arc."""
    sq = scorecard.squall_activation
    assert sq.squall_activated is True, f"expected squall arc, got {sq.gale_precip_shape} ({sq.squall_score})"
    assert sq.gale_precip_shape == "squall"
    assert sq.squall_score > 0.5
    assert sq.squall_pearson_r >= 0.60, f"squall arc realization too weak: {sq.squall_pearson_r}"


def test_diversity_spread_artist_cap_and_zero_avoid_tags(scorecard: EvalScorecard) -> None:
    """MMR spread, artist cap, and theme avoid_tags must hold across the entire matrix."""
    div = scorecard.diversity_compliance
    assert div.runs_evaluated >= 48
    assert div.mean_nearest >= 0.06, f"playlist diversity collapsed: {div.mean_nearest}"
    assert div.artist_cap_violations == 0, f"artist cap violated in {div.artist_cap_violations} runs"
    assert div.avoid_tag_violations == 0, f"avoid_tags leaked in {div.avoid_tag_violations} tracks"


def test_rationale_numeric_consistency_strict(scorecard: EvalScorecard) -> None:
    """Rationale inverse scales must match sky.notes within <5% relative error."""
    rat = scorecard.rationale_consistency
    assert rat.hpa_checks >= 16, f"too few 6h hPa rationale checks: {rat.hpa_checks}"
    assert rat.hpa_consistency_rate >= 0.95, f"6h hPa accuracy too low: {rat.hpa_consistency_rate}"
    assert rat.hpa_max_relative_error < 0.05, (
        f"rationale 6h hPa inverse-scale error >= 5%: {rat.hpa_max_relative_error:.4f}"
    )
    assert rat.bpm_target_checks > 0
    assert rat.bpm_consistency_rate >= 0.95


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
    assert payload["squall_activation"]["squall_activated"] is True
    assert payload["determinism_and_parity"]["seeded_determinism_pass"] is True
    assert payload["determinism_and_parity"]["a2ui_fixture_parity_pass"] is True


def test_e2e_sky_lab_postcard_nudge_diff_and_retrospective_smoke() -> None:
    """End-to-end offline HTTP smoke checks for Wave 2/3 sky, lab, and almanac endpoints."""
    headers = {"X-Barogroove-User": "eval-flywheel-smoke-user"}
    with TestClient(create_app()) as client:
        # 1. POST /api/sky/simulate
        sim = client.post(
            "/api/sky/simulate",
            json={
                "pressure_trend_6h": -0.85,
                "gust_variance": 0.9,
                "precip_intensity": 0.8,
                "theme_id": "petrichor",
                "genre_id": "ambient",
                "length": 10,
            },
        )
        assert sim.status_code == 200, sim.text
        sim_body = sim.json()
        assert "sonic" in sim_body and "arc" in sim_body and "rationale" in sim_body
        assert sim_body["bpm"] > 0

        # 2. GET /api/sky/forecast
        fc = client.get("/api/sky/forecast", params={"scenario": "front_collapse"})
        assert fc.status_code == 200, fc.text
        fc_body = fc.json()
        assert "classification" in fc_body and "trajectory" in fc_body

        # 3. POST /api/lab/postcard.svg
        svg_resp = client.post(
            "/api/lab/postcard.svg",
            json={
                "pressure_trend_6h": -0.8,
                "cloud_depth": 0.85,
                "theme_id": "petrichor",
                "title": "Eval Flywheel Postcard",
            },
        )
        assert svg_resp.status_code == 200, svg_resp.text
        assert "image/svg+xml" in svg_resp.headers.get("content-type", "")
        assert "<svg" in svg_resp.text and "</svg>" in svg_resp.text

        # 4. Seed a live forge for this user so almanac endpoints have real state
        forged = client.post(
            "/api/forge",
            headers=headers,
            json={
                "coordinates": {"latitude": 50.8503, "longitude": 4.3517, "label": "Brussels"},
                "theme_id": "petrichor",
                "genre_id": "any",
                "length": 6,
                "sink": "none",
                "seed": 42,
            },
        )
        assert forged.status_code == 200, forged.text

        # 5. GET /api/almanac/nudge-diff
        diff = client.get("/api/almanac/nudge-diff", headers=headers)
        assert diff.status_code == 200, diff.text
        diff_body = diff.json()
        assert diff_body["matrix_version"] == "sky9-sonic7-v1"
        assert len(diff_body["base_matrix"]) == 9
        assert len(diff_body["delta_matrix"]) == 9
        assert len(diff_body["effective_matrix"]) == 9
        assert isinstance(diff_body["divergences"], list)

        # 6. Live GET /api/almanac/retrospective
        retro = client.get("/api/almanac/retrospective", headers=headers)
        assert retro.status_code == 200, retro.text
        retro_body = retro.json()
        assert "highlights" in retro_body and "total_forges" in retro_body
        assert retro_body["total_forges"] >= 1
        assert len(retro_body["highlights"]) >= 1
