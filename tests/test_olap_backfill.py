"""Offline unit & regression tests for BG-W2B:
- BigQuery parameterized SQL & cache-key isolation
- Multi-turn QnA cache isolation & gcloud retry cleanup
- Shared backend.app.gcp_auth wiring across scrobbles, data_qna, dataviz, advisor
- Honest degradation & urlparse hostname validation for Spotify/Last.fm URLs
- Canonical 8-theme & CORRIDORS taxonomy sync
- Offline Open-Meteo Historical Archive weather backfill & real DataViz pressure_vs_bpm / PSI
"""

from __future__ import annotations

import json
import pathlib
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest

from backend.app.advisor import engine as advisor_engine
from backend.app.almanac import data_qna, scrobbles, seed_corpus
from backend.app.contracts import THEME_IDS
from backend.app.dataviz import engine as dataviz_engine
from backend.app.sonic.corridors import CORRIDORS
from scripts import backfill_scrobble_weather as backfill

# ---------------------------------------------------------------------------
# 1. BigQuery Parameterized SQL & Cache-Key Isolation
# ---------------------------------------------------------------------------


def test_analyze_playlist_cohort_uses_parameterized_array_for_injection_payload() -> None:
    captured: list[tuple[str, list[dict[str, Any]] | None]] = []

    def fake_bq(sql: str, *, query_parameters: list[dict[str, Any]] | None = None, **_kwargs: Any):
        captured.append((sql, query_parameters))
        return ([], "MISS", 0, 0.0)

    payload = "Evil'; DROP TABLE scrobbles; -- - Bad Track\nO'Brien' OR '1'='1 - Safe Song"
    with patch.object(scrobbles, "_run_bigquery_rest_query_cached", side_effect=fake_bq):
        resp = scrobbles.analyze_playlist_cohort(scrobbles.PlaylistCohortRequest(input_text=payload))

    assert resp.degraded is False
    assert resp.total_tracks == 2
    assert len(captured) == 1
    sql, params = captured[0]
    assert "WHERE artist_norm IN UNNEST(@artists)" in sql
    assert "DROP TABLE" not in sql
    assert "O'Brien" not in sql
    assert params is not None and len(params) == 1
    assert params[0]["name"] == "artists"
    assert params[0]["parameterType"] == {"type": "ARRAY", "arrayType": {"type": "STRING"}}
    values = [v["value"] for v in params[0]["parameterValue"]["arrayValues"]]
    assert any("drop table" in v for v in values)


def test_bigquery_cache_isolates_different_query_parameters(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(seed_corpus, "RUNTIME_CACHE_DIR", tmp_path)
    scrobbles.clear_bq_cache()

    sql = "SELECT COUNT(*) AS cnt FROM `barogroove-project.barogroove_analytics.scrobbles` WHERE artist_norm IN UNNEST(@artists)"
    params_a = [
        {
            "name": "artists",
            "parameterType": {"type": "ARRAY", "arrayType": {"type": "STRING"}},
            "parameterValue": {"arrayValues": [{"value": "stromae"}]},
        }
    ]
    params_b = [
        {
            "name": "artists",
            "parameterType": {"type": "ARRAY", "arrayType": {"type": "STRING"}},
            "parameterValue": {"arrayValues": [{"value": "portishead"}]},
        }
    ]
    # Populate memory cache for params_a via offline miss -> ensure params_b does NOT hit params_a
    rows_a, status_a, _, _ = scrobbles._run_bigquery_rest_query_cached(sql, query_parameters=params_a)
    assert rows_a is None and status_a == "OFFLINE_FALLBACK"

    # Manually insert cache entry under params_a's hash and verify params_b misses
    import hashlib

    norm_sql = " ".join(sql.split())
    key_a = hashlib.sha256(
        f"{norm_sql}\x00{json.dumps(params_a, sort_keys=True, separators=(',', ':'))}".encode()
    ).hexdigest()[:16]
    scrobbles._BQ_MEM_CACHE[key_a] = {"ts": 9999999999.0, "rows": [{"cnt": 42}]}

    hit_a, status_hit_a, _, _ = scrobbles._run_bigquery_rest_query_cached(sql, query_parameters=params_a)
    assert status_hit_a == "MEMORY_HIT"
    assert hit_a == [{"cnt": 42}]

    hit_b, status_hit_b, _, _ = scrobbles._run_bigquery_rest_query_cached(sql, query_parameters=params_b)
    assert status_hit_b == "OFFLINE_FALLBACK"
    assert hit_b is None
    scrobbles.clear_bq_cache()


# ---------------------------------------------------------------------------
# 2. Multi-Turn QnA Cache Isolation & Gcloud Cleanup
# ---------------------------------------------------------------------------


def test_normalize_question_key_isolates_history_and_chart_type() -> None:
    q = "What are my top artists?"
    k_base = data_qna._normalize_question_key(q)
    k_bar = data_qna._normalize_question_key(q, preferred_chart_type="bar")
    k_donut = data_qna._normalize_question_key(q, preferred_chart_type="donut")
    k_hist1 = data_qna._normalize_question_key(
        q, history=[{"role": "user", "content": "Filter to 2019 only"}]
    )
    k_hist2 = data_qna._normalize_question_key(
        q, history=[{"role": "user", "content": "Filter to 2024 only"}]
    )

    assert len({k_base, k_bar, k_donut, k_hist1, k_hist2}) == 5
    # Deterministic for identical inputs
    assert k_hist1 == data_qna._normalize_question_key(
        "  WHAT ARE MY TOP ARTISTS? ",
        history=[{"role": "USER", "content": "  filter to   2019 only "}],
    )


def test_multiturn_qna_does_not_collide_with_single_turn_or_other_history(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(seed_corpus, "RUNTIME_CACHE_DIR", tmp_path)
    data_qna.clear_qna_cache()

    calls: list[list[dict[str, str]]] = []

    def fake_live(question: str, history: list[dict[str, str]]) -> dict[str, Any]:
        calls.append(list(history))
        return {
            "answer_markdown": f"Answer for {len(history)} prior turns",
            "thoughts": [],
            "sql_query": "SELECT 1",
            "rows": [{"artist": "Stromae", "scrobble_count": 100 + len(history)}],
            "vega_config": None,
            "suggestions": [],
            "engine": "bigquery_data_qna_v1beta",
        }

    with patch.object(data_qna, "_call_live_gemini_data_analytics", side_effect=fake_live):
        r1 = data_qna.ask_data_qna(
            data_qna.DataQnARequest(
                question="Show me my top artists",
                history=[{"role": "user", "content": "Only from 2018"}],
                preferred_chart_type="bar",
            )
        )
        r2 = data_qna.ask_data_qna(
            data_qna.DataQnARequest(
                question="Show me my top artists",
                history=[{"role": "user", "content": "Only from 2024"}],
                preferred_chart_type="bar",
            )
        )
        r3 = data_qna.ask_data_qna(
            data_qna.DataQnARequest(
                question="Show me my top artists",
                history=[{"role": "user", "content": "Only from 2018"}],
                preferred_chart_type="bar",
            )
        )

    assert len(calls) == 2
    assert r1.cache_status == "BQ_QNA_LIVE"
    assert r2.cache_status == "BQ_QNA_LIVE"
    assert r3.cache_status == "MEMORY_HIT"
    data_qna.clear_qna_cache()


def test_data_qna_has_no_duplicate_gcloud_retry_tuple() -> None:
    src = pathlib.Path("backend/app/almanac/data_qna.py").read_text(encoding="utf-8")
    assert src.count('["gcloud", "auth", "print-access-token"]') == 1


# ---------------------------------------------------------------------------
# 3. Shared gcp_auth.py Wiring
# ---------------------------------------------------------------------------


def test_shared_gcp_auth_wired_across_all_four_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BG_WEATHER_OFFLINE", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    with (
        patch.object(scrobbles, "get_gcp_adc_token", return_value=("tok-scrob", "proj-a")) as m_scrob,
        patch.object(data_qna, "get_gcp_adc_token", return_value=("tok-qna", "proj-b")) as m_qna,
        patch.object(dataviz_engine, "get_gcp_adc_token", return_value=("tok-dv", "proj-c")) as m_dv,
        patch.object(advisor_engine, "get_gcp_adc_token", return_value=("tok-adv", "proj-d")) as m_adv,
    ):
        assert scrobbles._get_gcp_token() == "tok-scrob"
        assert data_qna._get_gcp_token() == "tok-qna"
        assert dataviz_engine._get_vertex_token() == ("tok-dv", "proj-c")
        assert advisor_engine._get_vertex_token() == ("tok-adv", "proj-d")
        assert m_scrob.called and m_qna.called and m_dv.called and m_adv.called


# ---------------------------------------------------------------------------
# 4. Honest Degradation & urlparse Hostname Validation
# ---------------------------------------------------------------------------


def test_unresolved_spotify_track_degrades_honestly_without_fake_stromae() -> None:
    resp = scrobbles.analyze_playlist_cohort(
        scrobbles.PlaylistCohortRequest(input_text="https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT")
    )
    assert resp.degraded is True
    assert resp.total_tracks == 0
    assert resp.track_matches == []
    assert len(resp.warnings) >= 1
    assert "Stromae" not in resp.playlist_title


def test_spotify_playlist_url_degrades_honestly_without_fake_preset() -> None:
    resp = scrobbles.analyze_playlist_cohort(
        scrobbles.PlaylistCohortRequest(input_text="https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M")
    )
    assert resp.degraded is True
    assert resp.total_tracks == 0
    assert resp.track_matches == []
    assert len(resp.warnings) >= 1


@pytest.mark.parametrize(
    "spoofed_url",
    [
        "https://evil.example/open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
        "https://spotify.com.evil.example/playlist/37i9dQZF1DXcBWIGoYBM5M",
        "https://evil.example/last.fm/music/Stromae/Formidable",
        "http://last.fm.evil.example/music/Georges+Brassens/_/Les+copains+d%27abord",
    ],
)
def test_spoofed_spotify_and_lastfm_hosts_rejected_by_urlparse(spoofed_url: str) -> None:
    assert scrobbles._is_spotify_url(spoofed_url) is False
    assert scrobbles._is_lastfm_url(spoofed_url) is False
    resp = scrobbles.analyze_playlist_cohort(scrobbles.PlaylistCohortRequest(input_text=spoofed_url))
    assert resp.degraded is True
    assert resp.total_tracks == 0
    assert any("allowlisted" in w.lower() for w in resp.warnings)


def test_valid_lastfm_url_passes_hostname_validation() -> None:
    url = "https://www.last.fm/music/Georges+Brassens/_/Les+copains+d%27abord"
    assert scrobbles._is_lastfm_url(url) is True
    resp = scrobbles.analyze_playlist_cohort(scrobbles.PlaylistCohortRequest(input_text=url))
    assert resp.degraded is False
    assert resp.total_tracks >= 1
    assert resp.track_matches[0].artist == "Georges Brassens"


# ---------------------------------------------------------------------------
# 5. Taxonomy Sync (Canonical 8 Themes & CORRIDORS)
# ---------------------------------------------------------------------------


def test_scrobbles_taxonomy_synced_to_canonical_eight_themes() -> None:
    canonical = set(THEME_IDS)
    assert set(scrobbles._THEME_COLORS.keys()) == canonical

    for artist, title in [
        ("Georges Brassens", "Chanson Test"),
        ("Massive Attack", "Teardrop"),
        ("Unknown Artist", "Atmospheric Signal"),
        ("Aphex Twin", "Xtal"),
    ]:
        dna = scrobbles._sonic_dna_for_track(artist, title)
        assert dna["weather_theme"] in canonical

    cohort = scrobbles.analyze_playlist_cohort(scrobbles.PlaylistCohortRequest(input_text="preset:chanson"))
    assert cohort.dominant_weather_theme in canonical
    for tm in cohort.track_matches:
        assert tm.weather_theme in canonical


def test_advisor_valid_genres_synced_to_corridors_without_post_rock() -> None:
    assert "post-rock" not in advisor_engine._VALID_GENRES
    assert set(advisor_engine._VALID_GENRES.keys()) == set(CORRIDORS.keys())


# ---------------------------------------------------------------------------
# 6. Historical Barometer Backfill & Real DataViz Pressure vs BPM / PSI
# ---------------------------------------------------------------------------


def _make_fake_open_meteo_payload(start_dt: datetime, hours: int) -> dict[str, Any]:
    times: list[str] = []
    pressures: list[float] = []
    temps: list[float] = []
    precips: list[float] = []
    for h in range(hours):
        dt = start_dt + timedelta(hours=h)
        times.append(dt.strftime("%Y-%m-%dT%H:00"))
        # Pressure climbs steadily from 996.0 hPa by +1.5 hPa/hour
        pressures.append(round(996.0 + h * 1.5, 2))
        temps.append(round(12.0 + (h % 6) * 0.5, 2))
        precips.append(0.8 if h % 3 == 0 else 0.0)
    return {
        "hourly": {
            "time": times,
            "pressure_msl": pressures,
            "temperature_2m": temps,
            "precipitation": precips,
        }
    }


def test_backfill_index_and_join_computes_pressure_trend_6h() -> None:
    start = datetime(2025, 3, 1, 0, 0, tzinfo=UTC)
    payload = _make_fake_open_meteo_payload(start, hours=12)
    idx = backfill.index_open_meteo_hourly(payload)

    assert idx["2025-03-01T00:00"]["pressure_msl"] == 996.0
    assert idx["2025-03-01T00:00"]["pressure_trend_6h"] is None
    assert idx["2025-03-01T06:00"]["pressure_msl"] == 1005.0
    assert idx["2025-03-01T06:00"]["pressure_trend_6h"] == 9.0
    assert idx["2025-03-01T06:00"]["precipitation"] == 0.8

    records = [
        {"artist": "Portishead", "title": "Roads", "played_at": "2025-03-01T06:42:10Z", "bpm_estimate": 92},
        {
            "artist": "Air",
            "title": "Kelly Watch the Stars",
            "played_at": "2020-01-01T00:00:00Z",
            "bpm_estimate": 118,
        },
    ]
    enriched, stats = backfill.join_scrobbles_with_weather(records, idx)
    assert stats == {"total": 2, "matched": 1, "unmatched": 1}
    assert enriched[0]["pressure_msl"] == 1005.0
    assert enriched[0]["pressure_trend_6h"] == 9.0
    assert enriched[0]["temperature_2m"] == 12.0
    assert "pressure_msl" not in enriched[1]
    # Input dicts were not mutated in place
    assert "pressure_msl" not in records[0]


def test_backfill_jsonl_offline_end_to_end_and_refuses_seed_corpus(tmp_path: pathlib.Path) -> None:
    input_file = tmp_path / "raw_scrobbles.jsonl"
    output_file = tmp_path / "scrobbles_weather.jsonl"
    cache_dir = tmp_path / "om_cache"

    start = datetime(2025, 5, 10, 0, 0, tzinfo=UTC)
    sample_rows = [
        {
            "catalog_id": f"wx_{i}",
            "artist": f"Artist {i}",
            "title": f"Track {i}",
            "played_at": (start + timedelta(hours=6 + i)).strftime("%Y-%m-%dT%H:15:00Z"),
            "bpm_estimate": 80 + i * 10,
            "energy_estimate": 0.4 + i * 0.08,
            "weather_theme": "petrichor",
        }
        for i in range(5)
    ]
    input_file.write_text("\n".join(json.dumps(r) for r in sample_rows) + "\n", encoding="utf-8")

    fetch_calls: list[str] = []

    def fake_fetcher(url: str) -> dict[str, Any]:
        fetch_calls.append(url)
        return _make_fake_open_meteo_payload(start, hours=16)

    stats = backfill.backfill_jsonl_file(
        input_file,
        output_file,
        fetcher=fake_fetcher,
        cache_dir=cache_dir,
    )
    assert stats == {"total": 5, "matched": 5, "unmatched": 0}
    assert len(fetch_calls) == 1
    assert output_file.is_file()

    # Second run hits disk cache -> 0 new HTTP fetches
    stats2 = backfill.backfill_jsonl_file(
        input_file,
        output_file,
        fetcher=fake_fetcher,
        cache_dir=cache_dir,
    )
    assert stats2["matched"] == 5
    assert len(fetch_calls) == 1

    # Refuses writing inside read-only data/scrobbles/
    with pytest.raises(seed_corpus.SeedCorpusWriteRefused):
        backfill.backfill_jsonl_file(
            input_file,
            seed_corpus.SEED_CORPUS_DIR / "forbidden_weather.jsonl",
            fetcher=fake_fetcher,
        )


def test_dataviz_dashboard_computes_real_pressure_vs_bpm_and_psi(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(seed_corpus, "RUNTIME_CACHE_DIR", tmp_path)
    backfill_file = tmp_path / "scrobbles_weather.jsonl"
    # Perfect positive linear correlation between pressure_msl and bpm_estimate => |r| == 1.0
    rows = [
        {
            "artist": "Massive Attack",
            "title": "Teardrop",
            "weather_theme": "storm_front",
            "bpm_estimate": 80,
            "energy_estimate": 0.45,
            "pressure_msl": 995.0,
            "pressure_trend_6h": -4.2,
        },
        {
            "artist": "Portishead",
            "title": "Glory Box",
            "weather_theme": "petrichor",
            "bpm_estimate": 95,
            "energy_estimate": 0.55,
            "pressure_msl": 1005.0,
            "pressure_trend_6h": -1.0,
        },
        {
            "artist": "Air",
            "title": "La femme d'argent",
            "weather_theme": "blue_hour",
            "bpm_estimate": 110,
            "energy_estimate": 0.65,
            "pressure_msl": 1015.0,
            "pressure_trend_6h": 1.2,
        },
        {
            "artist": "Stromae",
            "title": "Alors on danse",
            "weather_theme": "golden_hour",
            "bpm_estimate": 125,
            "energy_estimate": 0.80,
            "pressure_msl": 1025.0,
            "pressure_trend_6h": 3.5,
        },
    ]
    backfill_file.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    engine = dataviz_engine.DataVizEngine()
    dash = engine.get_dashboard(user_id="demo")

    assert len(dash.pressure_vs_bpm) == 4
    assert [p.pressure_hpa for p in dash.pressure_vs_bpm] == [995.0, 1005.0, 1015.0, 1025.0]
    assert dash.summary_stats.pressure_sensitivity_index == 1.0

    # Deterministic QnA pressure branch reports real stats when weather data exists
    qna_resp = dataviz_engine._deterministic_qna_fallback(
        "How does barometric pressure affect my BPM?",
        dash,
        [],
    )
    assert qna_resp.highlight_section == "pressure_vs_bpm"
    assert "995.0 hPa" in qna_resp.answer_text
    assert "1025.0 hPa" in qna_resp.answer_text
    assert "100% correlation" in qna_resp.answer_text
