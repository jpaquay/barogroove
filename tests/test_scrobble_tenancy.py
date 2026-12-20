"""Multi-tenant scrobble corpus isolation tests (closes TENANCY_AUDIT Finding 9).

Proves:
1. User A's imported personal corpus is NEVER readable, searchable, or
   cross-checkable by User B or by anonymous/unimported callers.
2. Anonymous and unimported callers receive ONLY the immutable read-only seed
   corpus (``data/scrobbles/``), explicitly flagged ``is_seed_corpus=True``.
3. ``sync_scrobbles_from_lastfm(user_id, ...)`` writes strictly into the
   authenticated user's isolated namespace and never mutates ``data/scrobbles/``
   or another user's cached indices.
4. Per-user catalog, artist-play, summary, search, and BigQuery query caches
   are strictly keyed by ``user_id`` inside bounded LRU+TTL stores.
5. FastAPI ``/api/almanac/*`` routes propagate caller identity end-to-end.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.almanac import scrobbles, seed_corpus
from backend.app.identity import ANONYMOUS_USER_ID
from backend.app.main import create_app


def _seed_corpus_fingerprint() -> dict[str, str]:
    root = seed_corpus.SEED_CORPUS_DIR
    if not root.is_dir():
        return {}
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.fixture(autouse=True)
def _isolated_runtime_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Direct all runtime cache writes into a per-test temp directory and reset caches."""
    monkeypatch.setattr(seed_corpus, "RUNTIME_CACHE_DIR", tmp_path / "runtime_cache")
    monkeypatch.setattr(scrobbles, "BQ_CACHE_DIR", tmp_path / "runtime_cache" / "bq_query_cache")
    scrobbles.reset_corpus_caches()
    before_seed = _seed_corpus_fingerprint()
    yield
    scrobbles.reset_corpus_caches()
    after_seed = _seed_corpus_fingerprint()
    assert after_seed == before_seed, "Read-only data/scrobbles/ seed corpus was mutated during test!"


def test_caches_are_bounded_lru_ttl_stores() -> None:
    for cache in (
        scrobbles._USER_CORPUS_CACHE,
        scrobbles._USER_SUMMARY_CACHE,
        scrobbles._USER_QUERY_CACHE,
        scrobbles._BQ_MEM_CACHE,
    ):
        assert isinstance(cache, scrobbles._BoundedLRUTTLCache)
        assert cache.maxsize >= 1
        assert cache.ttl_seconds > 0


def test_user_a_corpus_is_never_readable_or_searchable_by_user_b() -> None:
    scrobbles.import_user_scrobbles(
        "user_alpha",
        [
            {
                "artist": "Secret Quantum Quartet",
                "title": "Isobar Mirage",
                "album": "Private Pressings",
                "play_count": 42,
                "weather_theme": "storm_front",
                "tags": ["quantum-jazz", "private-alpha"],
                "uts": 1735689600,
            },
            {
                "artist": "Alpha Only Band",
                "title": "Barometric Drift",
                "play_count": 15,
                "weather_theme": "petrichor",
                "tags": ["private-alpha"],
                "uts": 1735776000,
            },
        ],
        lastfm_username="alpha_lfm",
    )

    # User A sees ONLY their own imported corpus, flagged is_seed_corpus=False.
    res_a = scrobbles.search_scrobbles("user_alpha", query="Secret Quantum Quartet")
    assert res_a.is_seed_corpus is False
    assert res_a.count == 1
    assert res_a.scrobbles[0].artist == "Secret Quantum Quartet"
    assert res_a.scrobbles[0].title == "Isobar Mirage"
    assert res_a.scrobbles[0].user_id == "user_alpha"
    assert res_a.analytics.total_scrobbles == 57
    assert res_a.analytics.unique_tracks == 2

    # User B (unimported) cannot see User A's corpus and gets read-only seed flagged is_seed_corpus=True.
    res_b_unimported = scrobbles.search_scrobbles("user_beta", query="Secret Quantum Quartet")
    assert res_b_unimported.is_seed_corpus is True
    assert res_b_unimported.count == 0

    res_b_seed = scrobbles.search_scrobbles("user_beta", limit=10)
    assert res_b_seed.is_seed_corpus is True
    assert res_b_seed.count > 0
    assert all("Secret Quantum Quartet" not in s.artist for s in res_b_seed.scrobbles)

    # User B imports their own corpus -> completely isolated from User A.
    scrobbles.import_user_scrobbles(
        "user_beta",
        [
            {
                "artist": "Velvet Barometer",
                "title": "Rainfront Nocturne",
                "play_count": 9,
                "weather_theme": "blue_hour",
                "tags": ["beta-ambient"],
                "uts": 1735862400,
            }
        ],
        lastfm_username="beta_lfm",
    )

    res_b_own = scrobbles.search_scrobbles("user_beta", query="Velvet Barometer")
    assert res_b_own.is_seed_corpus is False
    assert res_b_own.count == 1
    assert res_b_own.scrobbles[0].user_id == "user_beta"
    assert res_b_own.analytics.total_scrobbles == 9

    # Cross-search in both directions returns zero leaks.
    assert scrobbles.search_scrobbles("user_beta", query="Secret Quantum Quartet").count == 0
    assert scrobbles.search_scrobbles("user_beta", query="Alpha Only Band").count == 0
    assert scrobbles.search_scrobbles("user_alpha", query="Velvet Barometer").count == 0


def test_anonymous_and_unimported_callers_only_receive_seed_corpus() -> None:
    scrobbles.import_user_scrobbles(
        "user_alpha",
        [
            {
                "artist": "Confidential Synth Trio",
                "title": "Hidden Signal",
                "play_count": 20,
                "weather_theme": "nordic_fog",
                "uts": 1735689600,
            }
        ],
    )

    for caller in (ANONYMOUS_USER_ID, "demo", "unimported_user_gamma"):
        res = scrobbles.search_scrobbles(caller, query="Confidential Synth Trio")
        assert res.is_seed_corpus is True
        assert res.count == 0

        res_all = scrobbles.search_scrobbles(caller, limit=5)
        assert res_all.is_seed_corpus is True
        assert res_all.count > 0

        analytics_resp = scrobbles.query_complex_analytics(user_id=caller, artist_query="Confidential")
        assert analytics_resp.is_seed_corpus is True

    for forbidden in (ANONYMOUS_USER_ID, "demo", "", "   "):
        with pytest.raises(ValueError):
            scrobbles.import_user_scrobbles(forbidden, [{"artist": "X", "title": "Y"}])


def test_playlist_cohort_and_complex_analytics_are_tenant_isolated() -> None:
    scrobbles.import_user_scrobbles(
        "user_alpha",
        [
            {
                "artist": "Polar Isobar",
                "title": "Cold Front Waltz",
                "play_count": 33,
                "weather_theme": "first_frost",
                "uts": 1735689600,
            }
        ],
    )
    scrobbles.import_user_scrobbles(
        "user_beta",
        [
            {
                "artist": "Sahara Sirocco",
                "title": "Thermal Ridge",
                "play_count": 12,
                "weather_theme": "sirocco",
                "uts": 1735689600,
            }
        ],
    )

    req_alpha_track = scrobbles.PlaylistCohortRequest(input_text="Polar Isobar - Cold Front Waltz")

    cohort_a = scrobbles.analyze_playlist_cohort(req_alpha_track, user_id="user_alpha")
    assert cohort_a.is_seed_corpus is False
    assert cohort_a.exact_matches_count == 1
    assert cohort_a.total_historical_plays == 33

    cohort_b = scrobbles.analyze_playlist_cohort(req_alpha_track, user_id="user_beta")
    assert cohort_b.is_seed_corpus is False
    assert cohort_b.exact_matches_count == 0
    assert cohort_b.new_discovery_count == 1
    assert cohort_b.total_historical_plays == 0

    cohort_anon = scrobbles.analyze_playlist_cohort(req_alpha_track, user_id=ANONYMOUS_USER_ID)
    assert cohort_anon.is_seed_corpus is True
    assert cohort_anon.exact_matches_count == 0

    # Complex analytics offline fallback computes strictly per-user totals.
    olap_a = scrobbles.query_complex_analytics(user_id="user_alpha")
    assert olap_a.is_seed_corpus is False
    assert olap_a.matching_scrobbles == 33
    assert olap_a.top_artists[0]["artist"] == "Polar Isobar"
    assert "user_id = @user_id" in olap_a.sql_executed

    olap_b = scrobbles.query_complex_analytics(user_id="user_beta")
    assert olap_b.is_seed_corpus is False
    assert olap_b.matching_scrobbles == 12
    assert olap_b.top_artists[0]["artist"] == "Sahara Sirocco"


def test_bigquery_query_cache_is_keyed_strictly_by_user_id() -> None:
    sql = "SELECT COUNT(*) AS cnt FROM `barogroove-project.barogroove_analytics.scrobbles` WHERE user_id = @user_id"
    params = [
        {
            "name": "user_id",
            "parameterType": {"type": "STRING"},
            "parameterValue": {"value": "shared_param_probe"},
        }
    ]

    norm_sql = " ".join(sql.split())
    payload_base = f"{norm_sql}\x00{json.dumps(params, sort_keys=True, separators=(',', ':'))}"
    key_a = hashlib.sha256(f"uid:user_alpha\x00{payload_base}".encode()).hexdigest()[:16]
    scrobbles._BQ_MEM_CACHE[key_a] = {"ts": 9999999999.0, "rows": [{"cnt": 777}]}

    rows_a, status_a, _, _ = scrobbles._run_bigquery_rest_query_cached(
        sql, query_parameters=params, user_id="user_alpha"
    )
    assert status_a == "MEMORY_HIT"
    assert rows_a == [{"cnt": 777}]

    rows_b, status_b, _, _ = scrobbles._run_bigquery_rest_query_cached(
        sql, query_parameters=params, user_id="user_beta"
    )
    assert status_b == "OFFLINE_FALLBACK"
    assert rows_b is None


async def test_sync_scrobbles_from_lastfm_writes_only_to_user_namespace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """sync_scrobbles_from_lastfm writes ONLY into user_id's namespace, never data/scrobbles/ or User B."""
    monkeypatch.delenv("BG_WEATHER_OFFLINE", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(scrobbles, "_resolve_lastfm_api_key", lambda: "fake-lfm-key")
    monkeypatch.setattr(scrobbles, "_get_gcp_token", lambda: None)

    class _FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

        def read(self) -> bytes:
            return self._buf.read()

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    def _fake_urlopen(req_or_url: Any, timeout: float = 10.0) -> _FakeResp:
        url = req_or_url if isinstance(req_or_url, str) else req_or_url.full_url
        if "method=user.getInfo" in url:
            return _FakeResp({"user": {"playcount": "2", "artist_count": "1"}})
        if "method=user.getLovedTracks" in url:
            return _FakeResp({"lovedtracks": {"@attr": {"total": "1"}}})
        if "method=user.getRecentTracks" in url:
            return _FakeResp(
                {
                    "recenttracks": {
                        "@attr": {"totalPages": "1"},
                        "track": [
                            {
                                "artist": {"#text": "Synced Private Artist"},
                                "name": "Synced Private Track",
                                "album": {"#text": "Synced Album"},
                                "date": {"uts": "1736000000"},
                                "loved": "1",
                            },
                            {
                                "artist": {"#text": "Synced Private Artist"},
                                "name": "Synced Private Track",
                                "album": {"#text": "Synced Album"},
                                "date": {"uts": "1736000300"},
                                "loved": "0",
                            },
                        ],
                    }
                }
            )
        raise AssertionError(f"Unexpected URL fetched: {url}")

    monkeypatch.setattr(scrobbles.urllib.request, "urlopen", _fake_urlopen)

    synced = await scrobbles.sync_scrobbles_from_lastfm("user_sync_a", lastfm_username="alice_lfm")
    assert synced.is_seed_corpus is False
    assert synced.cache_status == "LIVE_LASTFM_SYNC"
    assert synced.count == 1
    assert synced.scrobbles[0].artist == "Synced Private Artist"
    assert synced.scrobbles[0].play_count == 2
    assert synced.scrobbles[0].user_id == "user_sync_a"

    # Files landed ONLY in user_sync_a's isolated runtime directory.
    user_a_dir = seed_corpus.user_cache_dir("user_sync_a")
    assert (user_a_dir / "track_catalog.jsonl").exists()
    assert (user_a_dir / "summary_cache.json").exists()
    assert not seed_corpus.is_seed_path(user_a_dir)

    # User B and anonymous callers cannot see user_sync_a's synced tracks.
    res_b = scrobbles.search_scrobbles("user_sync_b", query="Synced Private Artist")
    assert res_b.is_seed_corpus is True
    assert res_b.count == 0

    res_anon = scrobbles.search_scrobbles(ANONYMOUS_USER_ID, query="Synced Private Artist")
    assert res_anon.is_seed_corpus is True
    assert res_anon.count == 0


def test_user_namespace_blocks_path_traversal() -> None:
    slug_a = seed_corpus.user_namespace_slug("../../data/scrobbles")
    slug_b = seed_corpus.user_namespace_slug("data_scrobbles")
    assert slug_a != slug_b
    assert ".." not in slug_a
    assert "/" not in slug_a

    p = seed_corpus.user_writable_path("../../data/scrobbles", "summary_cache.json")
    assert not seed_corpus.is_seed_path(p)

    with pytest.raises(ValueError):
        seed_corpus.user_writable_path("user_alpha", "..", "..", "escape.json")


def test_almanac_http_routes_isolate_tenants_and_flag_seed_corpus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BG_ENVIRONMENT", "local")
    monkeypatch.setenv("BG_WEATHER_OFFLINE", "1")

    scrobbles.import_user_scrobbles(
        "http_user_a",
        [
            {
                "artist": "HTTP Isolated Ensemble",
                "title": "Tenant Wall",
                "play_count": 21,
                "weather_theme": "golden_hour",
                "uts": 1735689600,
            }
        ],
    )

    app = create_app()
    client = TestClient(app)

    # User A reads their own personal corpus over HTTP.
    r_a = client.get(
        "/api/almanac/scrobbles?query=HTTP+Isolated+Ensemble", headers={"X-Barogroove-User": "http_user_a"}
    )
    assert r_a.status_code == 200
    body_a = r_a.json()
    assert body_a["is_seed_corpus"] is False
    assert body_a["count"] == 1
    assert body_a["scrobbles"][0]["artist"] == "HTTP Isolated Ensemble"

    # User B (unimported) cannot see User A's track and receives is_seed_corpus=True.
    r_b = client.get(
        "/api/almanac/scrobbles?query=HTTP+Isolated+Ensemble", headers={"X-Barogroove-User": "http_user_b"}
    )
    assert r_b.status_code == 200
    body_b = r_b.json()
    assert body_b["is_seed_corpus"] is True
    assert body_b["count"] == 0

    # Unauthenticated local/demo caller receives is_seed_corpus=True and zero of User A's tracks.
    r_demo = client.get("/api/almanac/scrobbles?query=HTTP+Isolated+Ensemble")
    assert r_demo.status_code == 200
    body_demo = r_demo.json()
    assert body_demo["is_seed_corpus"] is True
    assert body_demo["count"] == 0

    # /api/almanac/scrobbles/analytics respects tenant isolation.
    r_olap_a = client.get("/api/almanac/scrobbles/analytics", headers={"X-Barogroove-User": "http_user_a"})
    assert r_olap_a.status_code == 200
    assert r_olap_a.json()["is_seed_corpus"] is False
    assert r_olap_a.json()["matching_scrobbles"] == 21

    r_olap_b = client.get("/api/almanac/scrobbles/analytics", headers={"X-Barogroove-User": "http_user_b"})
    assert r_olap_b.status_code == 200
    assert r_olap_b.json()["is_seed_corpus"] is True

    # /api/almanac/playlist-cohort-check respects tenant isolation.
    r_coh_a = client.post(
        "/api/almanac/playlist-cohort-check",
        json={"input_text": "HTTP Isolated Ensemble - Tenant Wall"},
        headers={"X-Barogroove-User": "http_user_a"},
    )
    assert r_coh_a.status_code == 200
    assert r_coh_a.json()["is_seed_corpus"] is False
    assert r_coh_a.json()["exact_matches_count"] == 1

    r_coh_b = client.post(
        "/api/almanac/playlist-cohort-check",
        json={"input_text": "HTTP Isolated Ensemble - Tenant Wall"},
        headers={"X-Barogroove-User": "http_user_b"},
    )
    assert r_coh_b.status_code == 200
    assert r_coh_b.json()["is_seed_corpus"] is True
    assert r_coh_b.json()["exact_matches_count"] == 0
