"""Offline unit & regression tests for Wave 2 Creative Atmospheric Lab (BG-W2C).

Covers:
  * POST /api/sky/simulate ("What-If Sky Lab" counterfactual simulator)
  * GET  /api/sky/forecast ("Storm Approaching" 3h/6h forecast lookahead)
  * backend/app/a2ui/postcard.py (zero-dep, XSS-escaped 1200x630 SVG generator)
  * POST /api/lab/postcard.svg & GET /api/forge/{playlist_id}/postcard.svg (owner/public checks)
  * main.py router wiring & Gemini 4 telemetry subtitle update
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend.app.a2ui.postcard import (
    POSTCARD_HEIGHT,
    POSTCARD_WIDTH,
    render_playlist_postcard_svg,
    render_postcard_svg,
)
from backend.app.a2ui.surfaces import build_telemetry_surface
from backend.app.config import Settings
from backend.app.container import get_container
from backend.app.contracts import (
    SONIC_DIMS,
    Coordinates,
    Playlist,
    Rationale,
    SkyVector,
    SonicVector,
)
from backend.app.errors import WeatherUnavailable
from backend.app.identity import ANONYMOUS_USER_ID
from backend.app.main import _OPTIONAL_ROUTERS, create_app
from backend.app.sky.fixtures import build_window


@pytest.fixture()
def client() -> TestClient:
    app = create_app(Settings(environment="local", weather_offline=True))
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. What-If Sky Lab (POST /api/sky/simulate)
# ---------------------------------------------------------------------------


def test_sky_simulate_falling_barometer_returns_full_counterfactual_payload(client: TestClient) -> None:
    payload = {
        "pressure_trend_6h": -0.92,
        "pressure_norm_deviation": -0.65,
        "golden_hour_proximity": 0.20,
        "gust_variance": 0.40,
        "cloud_depth": 0.85,
        "precip_intensity": 0.45,
        "genre_id": "krautrock",
    }
    resp = client.post("/api/sky/simulate", json=payload)
    assert resp.status_code == 200
    data = resp.json()

    assert set(data["sonic"].keys()) == set(SONIC_DIMS)
    assert all(0.0 <= v <= 1.0 for v in data["sonic"].values())
    assert 55.0 <= data["bpm"] <= 190.0
    assert data["arc"]["id"] == "collapse"
    assert len(data["arc"]["curve"]) == 18

    assert 1 <= len(data["attributions"]) <= 3
    for attr in data["attributions"]:
        assert {"sky_dim", "sonic_dim", "contribution", "direction", "note"} <= set(attr)
        assert attr["direction"] in ("up", "down")

    assert data["suggested_theme"]["id"] in ("petrichor", "storm_front")
    assert data["theme"]["id"] == data["suggested_theme"]["id"]
    assert data["corridor"]["id"] == "krautrock"
    assert data["rationale"]["headline"]
    assert data["rationale"]["body"]
    assert data["rationale"]["short_headline"]
    assert data["elapsed_ms"] >= 0.0

    # Determinism: identical inputs -> identical sonic, arc, attributions, rationale.
    resp2 = client.post("/api/sky/simulate", json=payload)
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data["sonic"] == data2["sonic"]
    assert data["bpm"] == data2["bpm"]
    assert data["arc"] == data2["arc"]
    assert data["attributions"] == data2["attributions"]
    assert data["rationale"] == data2["rationale"]


def test_sky_simulate_slider_and_theme_corridor_overrides_shift_output(client: TestClient) -> None:
    # Golden hour -> gloaming arc and golden_hour theme suggestion
    golden = client.post(
        "/api/sky/simulate",
        json={
            "pressure_trend_6h": 0.05,
            "golden_hour_proximity": 0.92,
            "sun_elevation": 0.12,
            "cloud_depth": 0.15,
        },
    )
    assert golden.status_code == 200
    g_data = golden.json()
    assert g_data["arc"]["id"] == "gloaming"
    assert g_data["suggested_theme"]["id"] == "golden_hour"

    # Scenario seeding + slider override flips collapse -> ridge
    flipped = client.post(
        "/api/sky/simulate",
        json={
            "scenario": "front_collapse",
            "pressure_trend_6h": 0.90,
            "golden_hour_proximity": 0.0,
            "gust_variance": 0.10,
            "precip_intensity": 0.0,
        },
    )
    assert flipped.status_code == 200
    assert flipped.json()["arc"]["id"] == "ridge"

    # Corridor comparison: drone vs post-punk on the same sky
    drone = client.post(
        "/api/sky/simulate",
        json={"pressure_trend_6h": -0.5, "theme_id": "gale_warning", "genre_id": "drone"},
    )
    punk = client.post(
        "/api/sky/simulate",
        json={"pressure_trend_6h": -0.5, "theme_id": "storm_front", "genre_id": "post-punk"},
    )
    assert drone.status_code == 200
    assert punk.status_code == 200
    # Retired theme alias resolves cleanly
    assert drone.json()["theme"]["id"] == "storm_front"
    assert punk.json()["bpm"] > drone.json()["bpm"]

    # Unknown theme_id returns 422 via domain error handler
    bad = client.post("/api/sky/simulate", json={"theme_id": "nonexistent_theme_xyz"})
    assert bad.status_code == 422


# ---------------------------------------------------------------------------
# 2. Storm Approaching Forecast Lookahead (GET /api/sky/forecast)
# ---------------------------------------------------------------------------


def test_sky_forecast_detects_approaching_front_and_sonic_shift(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # front_collapse ramps pressure down -11 hPa over the final 6h before window.now.time.
    # Returning that full window while querying at (window.now.time - 6h) exercises the
    # exact future-tail forecast lookahead path used with Open-Meteo's forecast hours.
    win = build_window("front_collapse")
    target_t = win.now.time - timedelta(hours=6)
    obs_minus_6h = min(win.history, key=lambda o: abs((o.time - target_t).total_seconds()))
    win_with_tail = win.model_copy(update={"now": obs_minus_6h})
    at_minus_6h = obs_minus_6h.time.isoformat()

    class _ForecastWeather:
        name = "fixture-with-forecast-tail"

        async def window(self, coords: Coordinates, at: datetime | None = None):
            return win_with_tail

    monkeypatch.setattr(get_container(), "weather", lambda: _ForecastWeather())

    resp = client.get("/api/sky/forecast", params={"at": at_minus_6h})
    assert resp.status_code == 200
    data = resp.json()

    assert data["classification"] == "front_approaching"
    assert data["horizon_hours"] == 6
    assert data["pressure_slope_6h"] is not None
    assert data["pressure_slope_6h"] <= -2.5
    assert data["pressure_slope_3h"] is not None
    assert "Storm approaching" in data["note"]
    assert len(data["trajectory"]) >= 2

    shift = data["sonic_shift"]
    assert set(shift["current"].keys()) == set(SONIC_DIMS)
    assert set(shift["in_6h"].keys()) == set(SONIC_DIMS)
    assert set(shift["delta"].keys()) == set(SONIC_DIMS)
    assert shift["current"] != shift["in_6h"]
    assert any(abs(v) > 0.0 for v in shift["delta"].values())


def test_sky_forecast_steady_when_no_future_tail(client: TestClient) -> None:
    resp = client.get("/api/sky/forecast", params={"scenario": "front_collapse"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["classification"] == "steady"
    assert data["horizon_hours"] == 0
    assert data["degraded"] is False


def test_sky_forecast_degrades_gracefully_without_500(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _BrokenWeather:
        name = "broken-test-feed"

        async def window(self, coords: Coordinates, at: datetime | None = None) -> None:
            raise WeatherUnavailable("upstream 503")

    monkeypatch.setattr(get_container(), "weather", lambda: _BrokenWeather())

    resp = client.get("/api/sky/forecast")
    assert resp.status_code == 200
    data = resp.json()
    assert data["degraded"] is True
    assert data["classification"] == "steady"
    assert data["degradations"]


# ---------------------------------------------------------------------------
# 3. Shareable SVG Barograph Postcard (unit + XSS + HTTP endpoints)
# ---------------------------------------------------------------------------


def test_render_postcard_svg_is_valid_1200x630_xml_and_xss_escaped() -> None:
    sky = SkyVector(
        pressure_trend_6h=-0.82,
        pressure_norm_deviation=-0.45,
        golden_hour_proximity=0.65,
        gust_variance=0.50,
        cloud_depth=0.72,
        precip_intensity=0.35,
        coordinates=Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels"),
    )
    sonic = SonicVector(
        valence=0.36,
        energy=0.44,
        tempo=0.32,
        acousticness=0.55,
        density=0.41,
        grit=0.48,
        spatiality=0.76,
    )
    xss_title = 'Storm <script>alert("xss")</script> & "Quotes"'
    xss_headline = 'Pressure fell <img src=x onerror=alert(1)> — "lean in"'
    xss_location = 'Brussels" onload="alert(1)'

    svg = render_postcard_svg(
        sky=sky,
        sonic=sonic,
        theme_id="petrichor",
        genre_id="krautrock",
        title=xss_title,
        headline=xss_headline,
        location_label=xss_location,
        pressure_series=[1016.0, 1014.5, 1012.8, 1010.2, 1008.4, 1006.9],
    )

    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert root.attrib["width"] == str(POSTCARD_WIDTH)
    assert root.attrib["height"] == str(POSTCARD_HEIGHT)
    assert root.attrib["viewBox"] == f"0 0 {POSTCARD_WIDTH} {POSTCARD_HEIGHT}"

    # XSS assertions: zero raw script tags or unescaped event handlers
    assert "<script" not in svg.lower()
    assert "<img" not in svg.lower()
    assert 'onload="alert' not in svg
    assert "&lt;script&gt;" in svg
    assert "&quot;" in svg

    # Visual sections present
    assert 'id="bg-grad"' in svg
    assert "6H BAROGRAPH" in svg
    assert "ARC SILHOUETTE" in svg
    assert "SONIC TARGET METERS" in svg
    assert f"{round(sonic.tempo_bpm)} BPM" in svg
    for label in ("Valence", "Energy", "Tempo", "Acoustic", "Density", "Grit", "Reverb"):
        assert label in svg


def test_post_lab_postcard_svg_endpoint(client: TestClient) -> None:
    resp = client.post(
        "/api/lab/postcard.svg",
        json={
            "pressure_trend_6h": -0.75,
            "golden_hour_proximity": 0.80,
            "theme_id": "golden_hour",
            "genre_id": "ambient",
            "title": "Dusk Over Ghent",
            "location_label": "Ghent",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/svg+xml")
    assert "default-src 'none'" in resp.headers.get("content-security-policy", "")

    root = ET.fromstring(resp.text)
    assert root.attrib["width"] == "1200"
    assert root.attrib["height"] == "630"
    assert "Dusk Over Ghent" in resp.text
    assert "Golden Hour" in resp.text


@pytest.mark.asyncio
async def test_get_forge_playlist_postcard_enforces_owner_and_public_checks(client: TestClient) -> None:
    almanac = get_container().almanac()
    sky = SkyVector(pressure_trend_6h=-0.7, cloud_depth=0.8)
    sonic = SonicVector(
        valence=0.35, energy=0.45, tempo=0.34, acousticness=0.5, density=0.4, grit=0.45, spatiality=0.7
    )
    rationale = Rationale(
        headline="Barometer falling 8.1 hPa; motorik pulse engaged.",
        body="Falling pressure asks for steady propulsion.",
    )

    alice_pl = Playlist(
        id="pl-alice-private-1",
        title="Alice Private Storm",
        sky=sky,
        sonic_target=sonic,
        theme_id="petrichor",
        genre_id="krautrock",
        rationale=rationale,
        created_at=datetime(2026, 3, 14, 17, 5, tzinfo=UTC),
        user_id="alice-owner-uid",
        coordinates=Coordinates(latitude=50.85, longitude=4.35, label="Brussels"),
    )
    anon_pl = Playlist(
        id="pl-public-demo-1",
        title="Public Barograph Demo",
        sky=sky,
        sonic_target=sonic,
        theme_id="storm_front",
        genre_id="any",
        rationale=rationale,
        created_at=datetime(2026, 3, 14, 17, 6, tzinfo=UTC),
        user_id=ANONYMOUS_USER_ID,
        coordinates=Coordinates(latitude=50.85, longitude=4.35, label="Brussels"),
    )

    await almanac.record_forge(alice_pl)
    await almanac.record_forge(anon_pl)

    # Owner can fetch their private playlist postcard
    ok_owner = client.get(
        "/api/forge/pl-alice-private-1/postcard.svg",
        headers={"X-Barogroove-User": "alice-owner-uid"},
    )
    assert ok_owner.status_code == 200
    assert ok_owner.headers["content-type"].startswith("image/svg+xml")
    assert "Alice Private Storm" in ok_owner.text
    ET.fromstring(ok_owner.text)

    # Different authenticated user is forbidden (403)
    denied_other = client.get(
        "/api/forge/pl-alice-private-1/postcard.svg",
        headers={"X-Barogroove-User": "bob-other-uid"},
    )
    assert denied_other.status_code == 403

    # Unauthenticated caller is rejected (401) for private playlist
    denied_anon = client.get("/api/forge/pl-alice-private-1/postcard.svg")
    assert denied_anon.status_code == 401

    # Anonymous/public demo playlist is accessible without auth
    ok_public = client.get("/api/forge/pl-public-demo-1/postcard.svg")
    assert ok_public.status_code == 200
    assert "Public Barograph Demo" in ok_public.text
    ET.fromstring(ok_public.text)

    # Unknown playlist returns 404
    missing = client.get("/api/forge/pl-does-not-exist/postcard.svg")
    assert missing.status_code == 404

    # Direct helper smoke test
    svg = render_playlist_postcard_svg(alice_pl)
    assert "Alice Private Storm" in svg


# ---------------------------------------------------------------------------
# 4. Router wiring & A2UI Gemini 4 telemetry subtitle
# ---------------------------------------------------------------------------


def test_lab_router_wired_and_telemetry_subtitle_updated() -> None:
    assert "backend.app.routes.lab" in _OPTIONAL_ROUTERS

    messages = build_telemetry_surface([], {}, surface_id="telemetry")
    data_model = next(m["updateDataModel"]["contents"] for m in messages if "updateDataModel" in m)
    subtitle = data_model["telemetry"]["subtitle"]
    assert subtitle == "Live Vertex AI Gemini 4 Hydrogen & Neon Trace Stream"
    assert "Gemini 2.5" not in subtitle
