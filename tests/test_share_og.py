"""Offline unit & regression tests for BG-W5C Public Playlist OG Share & Barograph Postcard caching.

Covers:
  * GET /share/{playlist_id} OpenGraph / Twitter Card tags, canonical link, Cache-Control
  * Strict HTML/SVG XSS escaping for untrusted titles, headlines, locations, and IDs
  * Strict tenancy: ONLY playlists explicitly marked ``public is True`` are served;
    private, anonymous-unmarked, non-bool, and nonexistent IDs return honest 404
    without leaking owner UID, tracks, or title
  * Bounded LRU + TTL postcard cache (<= 128 cards, 1h TTL) in postcard.py
  * ETag / If-None-Match (304 Not Modified) support for public postcards & share pages
  * firebase_cfg/firebase.json ``/share/**`` rewrite to barogroove-api (europe-west1)
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.a2ui import postcard as postcard_mod
from backend.app.a2ui.postcard import (
    POSTCARD_CACHE_MAXSIZE,
    POSTCARD_CACHE_TTL_S,
    POSTCARD_HEIGHT,
    POSTCARD_WIDTH,
    PostcardCache,
    clear_public_postcard_cache,
    etag_matches,
    render_public_playlist_postcard,
)
from backend.app.config import Settings
from backend.app.container import get_container
from backend.app.contracts import (
    Coordinates,
    Playlist,
    Rationale,
    ScoredTrack,
    SkyVector,
    SonicVector,
    Track,
)
from backend.app.identity import ANONYMOUS_USER_ID
from backend.app.main import _OPTIONAL_ROUTERS, create_app
from backend.app.middleware.rate_limit import TokenBucketLimiter
from backend.app.routes.share import reset_share_rate_limiter, set_share_rate_limiter

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_playlist(
    *,
    playlist_id: str,
    title: str = "Falling Glass Over Brussels",
    headline: str = "Barometer dropped 8.4 hPa; motorik pulse engaged.",
    location: str = "Brussels",
    user_id: str | None = "secret-owner-uid-999",
    public: Any = None,
) -> Playlist:
    sky = SkyVector(
        pressure_trend_6h=-0.82,
        pressure_norm_deviation=-0.45,
        golden_hour_proximity=0.60,
        gust_variance=0.45,
        cloud_depth=0.78,
        precip_intensity=0.30,
        coordinates=Coordinates(latitude=50.8503, longitude=4.3517, label=location),
    )
    sonic = SonicVector(
        valence=0.38,
        energy=0.52,
        tempo=0.44,
        acousticness=0.48,
        density=0.42,
        grit=0.50,
        spatiality=0.72,
    )
    pl = Playlist(
        id=playlist_id,
        title=title,
        tracks=[
            ScoredTrack(
                track=Track(title="Secret Private Track Title", artist="Hidden Artist"),
                score=0.91,
                position=1,
            )
        ],
        sky=sky,
        sonic_target=sonic,
        theme_id="petrichor",
        genre_id="krautrock",
        rationale=Rationale(headline=headline, body="Falling pressure asks for steady propulsion."),
        created_at=datetime(2026, 3, 14, 17, 5, tzinfo=UTC),
        user_id=user_id,
        coordinates=Coordinates(latitude=50.8503, longitude=4.3517, label=location),
    )
    if public is not None:
        object.__setattr__(pl, "public", public)
    return pl


@pytest.fixture()
def client() -> TestClient:
    clear_public_postcard_cache()
    set_share_rate_limiter(None)
    reset_share_rate_limiter()
    app = create_app(Settings(environment="local", weather_offline=True, public_host="bg.netdev.be"))
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. OpenGraph / Twitter Card tags, canonical link, and Cache-Control
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_share_page_returns_valid_og_and_twitter_meta_tags(client: TestClient) -> None:
    almanac = get_container().almanac()
    pl = _make_playlist(
        playlist_id="pub-og-1",
        title="Midnight Petrichor",
        headline="Barometer falling fast across Ghent.",
        location="Ghent",
        user_id="owner-must-not-leak-42",
        public=True,
    )
    await almanac.record_forge(pl)

    resp = client.get("/share/pub-og-1")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert resp.headers["cache-control"] == "public, max-age=3600"
    assert resp.headers.get("etag")
    assert resp.headers.get("x-content-type-options") == "nosniff"

    body = resp.text
    assert "<!DOCTYPE html>" in body
    assert '<link rel="canonical" href="https://bg.netdev.be/share/pub-og-1" />' in body
    assert '<meta property="og:title" content="Midnight Petrichor — BAROGROOVE" />' in body
    assert '<meta property="og:description" content="Barometer falling fast across Ghent.' in body
    assert '<meta property="og:image" content="https://bg.netdev.be/share/pub-og-1/postcard.svg" />' in body
    assert '<meta property="og:url" content="https://bg.netdev.be/share/pub-og-1" />' in body
    assert '<meta name="twitter:card" content="summary_large_image" />' in body
    assert '<meta name="twitter:image" content="https://bg.netdev.be/share/pub-og-1/postcard.svg" />' in body
    assert 'href="https://bg.netdev.be"' in body

    # Owner UID must never appear in public share HTML
    assert "owner-must-not-leak-42" not in body


# ---------------------------------------------------------------------------
# 2. Strict XSS escaping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_share_page_and_postcard_strictly_escape_xss_payloads(client: TestClient) -> None:
    almanac = get_container().almanac()
    pl = _make_playlist(
        playlist_id="pub-xss-1",
        title='Rain"><script>alert(1)</script> & "Quotes"',
        headline='Drop <img src=x onerror=alert("pwn")> & <b>bold</b>',
        location='Brussels" autofocus onfocus="alert(2)',
        public=True,
    )
    await almanac.record_forge(pl)

    page = client.get("/share/pub-xss-1")
    assert page.status_code == 200
    html_body = page.text
    assert "<script>" not in html_body.lower()
    assert "<img src=x" not in html_body.lower()
    assert 'onfocus="alert' not in html_body.lower()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_body
    assert "&quot;" in html_body

    card = client.get("/share/pub-xss-1/postcard.svg")
    assert card.status_code == 200
    svg_body = card.text
    assert "<script" not in svg_body.lower()
    assert "<img" not in svg_body.lower()
    assert "&lt;script&gt;" in svg_body
    root = ET.fromstring(svg_body)
    assert root.attrib["width"] == str(POSTCARD_WIDTH)
    assert root.attrib["height"] == str(POSTCARD_HEIGHT)

    # Malicious path parameter returns 404 and does not reflect payload
    bad = client.get("/share/%3Cscript%3Ealert(1)%3C%2Fscript%3E")
    assert bad.status_code == 404
    assert "<script>" not in bad.text.lower()
    assert "alert(1)" not in bad.text


# ---------------------------------------------------------------------------
# 3. Strict tenancy: private / unmarked / non-bool / nonexistent -> 404
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_private_unmarked_and_nonexistent_playlists_return_404_without_leaks(
    client: TestClient,
) -> None:
    almanac = get_container().almanac()
    private_explicit = _make_playlist(
        playlist_id="priv-explicit-1",
        title="Alice Secret Diary Mix",
        user_id="alice-secret-uid",
        public=False,
    )
    private_unmarked = _make_playlist(
        playlist_id="priv-unmarked-1",
        title="Bob Unmarked Mix",
        user_id="bob-secret-uid",
        public=None,
    )
    anon_unmarked = _make_playlist(
        playlist_id="anon-unmarked-1",
        title="Anonymous Unshared Mix",
        user_id=ANONYMOUS_USER_ID,
        public=None,
    )
    non_bool_public = _make_playlist(
        playlist_id="non-bool-pub-1",
        title="String True Must Fail",
        user_id="charlie-secret-uid",
        public="true",
    )
    for pl in (private_explicit, private_unmarked, anon_unmarked, non_bool_public):
        await almanac.record_forge(pl)

    for pid, secrets in (
        ("priv-explicit-1", ("Alice Secret Diary Mix", "alice-secret-uid", "Secret Private Track Title")),
        ("priv-unmarked-1", ("Bob Unmarked Mix", "bob-secret-uid", "Secret Private Track Title")),
        ("anon-unmarked-1", ("Anonymous Unshared Mix", ANONYMOUS_USER_ID, "Secret Private Track Title")),
        ("non-bool-pub-1", ("String True Must Fail", "charlie-secret-uid", "Secret Private Track Title")),
        ("does-not-exist-999", ("Secret Private Track Title",)),
    ):
        for path in (f"/share/{pid}", f"/share/{pid}/postcard.svg"):
            resp = client.get(path)
            assert resp.status_code == 404, f"Expected 404 for {path}, got {resp.status_code}"
            assert resp.headers.get("cache-control") == "no-store"
            for secret in secrets:
                assert secret not in resp.text


@pytest.mark.asyncio
async def test_firestore_style_repository_enforces_raw_public_flag(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pub_pl = _make_playlist(playlist_id="fs-pub-1", title="Firestore Public Mix", user_id="fs-owner-1")
    priv_pl = _make_playlist(playlist_id="fs-priv-1", title="Firestore Private Mix", user_id="fs-owner-2")

    pub_doc = pub_pl.model_dump(mode="json")
    pub_doc["public"] = True
    priv_doc = priv_pl.model_dump(mode="json")
    priv_doc["public"] = False

    class _FakeForgesRepo:
        async def get(self, playlist_id: str) -> dict[str, Any] | None:
            return {"fs-pub-1": pub_doc, "fs-priv-1": priv_doc}.get(playlist_id)

    class _FakeFirestoreAlmanac:
        _repos = SimpleNamespace(forges=_FakeForgesRepo())

        @staticmethod
        def _to_playlist(row: dict[str, Any]) -> Playlist:
            cleaned = {k: v for k, v in row.items() if k not in {"public", "updated_at"}}
            return Playlist.model_validate(cleaned)

    monkeypatch.setattr(get_container(), "almanac", lambda: _FakeFirestoreAlmanac())

    ok = client.get("/share/fs-pub-1")
    assert ok.status_code == 200
    assert "Firestore Public Mix" in ok.text
    assert "fs-owner-1" not in ok.text

    denied = client.get("/share/fs-priv-1")
    assert denied.status_code == 404
    assert "Firestore Private Mix" not in denied.text
    assert "fs-owner-2" not in denied.text


# ---------------------------------------------------------------------------
# 4. Bounded LRU + TTL postcard cache and ETag / If-None-Match (304)
# ---------------------------------------------------------------------------


def test_postcard_cache_enforces_max_128_lru_eviction_and_ttl_expiry() -> None:
    now = [1000.0]
    cache = PostcardCache(maxsize=999, ttl_seconds=3600.0, clock=lambda: now[0])
    assert cache.maxsize == POSTCARD_CACHE_MAXSIZE == 128
    assert cache.ttl_seconds == POSTCARD_CACHE_TTL_S == 3600.0

    # Fill 130 items -> capped at 128, oldest evicted
    for i in range(130):
        cache.set(f"k-{i}", f"<svg>{i}</svg>")
    assert len(cache) == 128
    assert cache.get("k-0") is None
    assert cache.get("k-1") is None
    assert cache.get("k-2") is not None

    # LRU touch: touching k-2 keeps it alive when k-130 is inserted, evicting k-3
    cache.set("k-130", "<svg>130</svg>")
    assert cache.get("k-2") is not None
    assert cache.get("k-3") is None

    # Advance clock past 1h TTL -> entries expire
    now[0] += 3601.0
    assert cache.get("k-2") is None
    assert len(cache) == 0


def test_etag_matches_handles_strong_weak_list_and_wildcard() -> None:
    tag = '"abc123def456"'
    assert etag_matches('"abc123def456"', tag) is True
    assert etag_matches('W/"abc123def456"', tag) is True
    assert etag_matches('"other", "abc123def456"', tag) is True
    assert etag_matches("*", tag) is True
    assert etag_matches('"different"', tag) is False
    assert etag_matches(None, tag) is False


@pytest.mark.asyncio
async def test_public_postcard_svg_caching_and_etag_304(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    almanac = get_container().almanac()
    pl = _make_playlist(playlist_id="pub-etag-1", title="Cached Storm", public=True)
    await almanac.record_forge(pl)

    render_calls = 0
    real_render = postcard_mod.render_playlist_postcard_svg

    def _counting_render(playlist: Playlist, *, pressure_series: Sequence[float] | None = None) -> str:
        nonlocal render_calls
        render_calls += 1
        return real_render(playlist, pressure_series=pressure_series)

    monkeypatch.setattr(postcard_mod, "render_playlist_postcard_svg", _counting_render)

    # First request renders and caches the SVG
    first = client.get("/share/pub-etag-1/postcard.svg")
    assert first.status_code == 200
    assert first.headers["content-type"].startswith("image/svg+xml")
    assert first.headers["cache-control"] == "public, max-age=3600"
    etag = first.headers["etag"]
    assert etag.startswith('"') and etag.endswith('"')
    assert render_calls == 1
    ET.fromstring(first.text)

    # Second request hits LRU cache without re-rendering
    second = client.get("/share/pub-etag-1/postcard.svg")
    assert second.status_code == 200
    assert second.headers["etag"] == etag
    assert render_calls == 1

    # Conditional GET with matching ETag returns 304 Not Modified
    not_mod = client.get("/share/pub-etag-1/postcard.svg", headers={"If-None-Match": etag})
    assert not_mod.status_code == 304
    assert not_mod.headers["etag"] == etag
    assert not_mod.headers["cache-control"] == "public, max-age=3600"
    assert not_mod.content == b""
    assert render_calls == 1

    # Conditional GET with non-matching ETag returns 200
    mismatch = client.get("/share/pub-etag-1/postcard.svg", headers={"If-None-Match": '"stale-etag"'})
    assert mismatch.status_code == 200
    assert mismatch.headers["etag"] == etag

    # Share HTML page also honors ETag / 304
    page1 = client.get("/share/pub-etag-1")
    assert page1.status_code == 200
    page_etag = page1.headers["etag"]
    page_304 = client.get("/share/pub-etag-1", headers={"If-None-Match": page_etag})
    assert page_304.status_code == 304
    assert page_304.content == b""

    # Direct helper smoke test
    cached = render_public_playlist_postcard(pl)
    assert cached.etag == etag
    assert render_calls == 1


# ---------------------------------------------------------------------------
# 5. Router wiring and firebase_cfg/firebase.json rewrite
# ---------------------------------------------------------------------------


def test_share_router_wired_and_firebase_rewrite_configured() -> None:
    assert "backend.app.routes.share" in _OPTIONAL_ROUTERS

    cfg = json.loads((REPO_ROOT / "firebase_cfg/firebase.json").read_text(encoding="utf-8"))
    rewrites = cfg["hosting"]["rewrites"]
    sources = [r["source"] for r in rewrites]
    assert "/share/**" in sources
    assert sources.index("/share/**") < sources.index("**")

    share_rule = next(r for r in rewrites if r["source"] == "/share/**")
    assert share_rule["run"]["serviceId"] == "barogroove-api"
    assert share_rule["run"]["region"] == "europe-west1"


# ---------------------------------------------------------------------------
# 6. Per-IP token-bucket rate limiting (429 + Retry-After, no private leak)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_share_endpoints_enforce_per_ip_rate_limit_without_leaking_private_ids(
    client: TestClient,
) -> None:
    almanac = get_container().almanac()
    pub = _make_playlist(playlist_id="rl-pub-1", title="Public Mix", public=True)
    priv = _make_playlist(playlist_id="rl-priv-1", title="Private Secret Mix", public=False)
    await almanac.record_forge(pub)
    await almanac.record_forge(priv)

    set_share_rate_limiter(TokenBucketLimiter(requests_per_minute=60, burst=2))
    try:
        ip_a = {"X-Forwarded-For": "203.0.113.10"}
        ip_b = {"X-Forwarded-For": "203.0.113.20"}

        # Two requests from IP A consume its burst (HTML + SVG)
        assert client.get("/share/rl-pub-1", headers=ip_a).status_code == 200
        assert client.get("/share/rl-pub-1/postcard.svg", headers=ip_a).status_code == 200

        # Third request from IP A returns 429 + Retry-After on both public and private IDs
        throttled_pub = client.get("/share/rl-pub-1", headers=ip_a)
        assert throttled_pub.status_code == 429
        assert int(throttled_pub.headers["retry-after"]) >= 1
        assert throttled_pub.headers["cache-control"] == "no-store"

        throttled_priv = client.get("/share/rl-priv-1/postcard.svg", headers=ip_a)
        assert throttled_priv.status_code == 429
        assert int(throttled_priv.headers["retry-after"]) >= 1
        assert "Private Secret Mix" not in throttled_priv.text

        # Different IP B still has its own independent bucket
        assert client.get("/share/rl-pub-1", headers=ip_b).status_code == 200
        assert client.get("/share/rl-priv-1", headers=ip_b).status_code == 404
    finally:
        set_share_rate_limiter(None)
