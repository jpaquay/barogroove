"""Unit tests for GoogleWeatherSource (`weather.googleapis.com` client) and GCP ADC cache."""

from __future__ import annotations

import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

_BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.config import Settings  # noqa: E402
from app.contracts import Coordinates, WeatherSource  # noqa: E402
from app.gcp_auth import (  # noqa: E402
    get_gcp_adc_headers,
    get_gcp_adc_headers_async,
    get_gcp_adc_token,
    reset_gcp_token_cache,
)
from app.sky.fixtures import FixtureWeatherSource  # noqa: E402
from app.sky.google_weather import (  # noqa: E402
    _CURRENT_URL,
    _HISTORY_URL,
    GoogleWeatherSource,
    _obs_from_google_payload,
)


def test_obs_from_google_payload_maps_all_fields() -> None:
    payload = {
        "temperature": {"degrees": 18.4, "unit": "CELSIUS"},
        "feelsLikeTemperature": {"degrees": 17.9, "unit": "CELSIUS"},
        "airPressure": {"meanSeaLevelMillibars": 1024.8},
        "cloudCover": 72,
        "precipitation": {"qpf": {"quantity": 0.4, "unit": "MILLIMETERS"}},
        "wind": {
            "speed": {"value": 14.0, "unit": "KILOMETERS_PER_HOUR"},
            "gust": {"value": 23.0, "unit": "KILOMETERS_PER_HOUR"},
        },
        "relativeHumidity": 68,
    }
    ts = datetime(2026, 9, 12, 9, 0, tzinfo=UTC)
    obs = _obs_from_google_payload(payload, ts)
    assert obs.time == ts
    assert obs.temperature_2m == pytest.approx(18.4)
    assert obs.apparent_temperature == pytest.approx(17.9)
    assert obs.surface_pressure == pytest.approx(1024.8)
    assert obs.pressure_msl == pytest.approx(1024.8)
    assert obs.cloud_cover == pytest.approx(72.0)
    assert obs.precipitation == pytest.approx(0.4)
    assert obs.wind_gusts_10m == pytest.approx(23.0)
    assert obs.relative_humidity_2m == pytest.approx(68.0)


@pytest.mark.asyncio
async def test_google_weather_source_falls_back_when_no_adc(monkeypatch: pytest.MonkeyPatch) -> None:
    fallback = FixtureWeatherSource()
    src = GoogleWeatherSource(
        settings=Settings(weather_offline=False),
        fallback=fallback,  # type: ignore[arg-type]
    )
    monkeypatch.setattr(src, "_get_adc_headers", lambda: None)

    coords = Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels")
    win = await src.window(coords, datetime(2026, 9, 12, 9, 0, tzinfo=UTC))
    assert win.coordinates == coords
    assert win.now.temperature_2m is not None


@pytest.mark.asyncio
async def test_google_weather_source_http_200_parallel_fetch_and_daylight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 200 path fetches current+history in parallel and computes daylight via datetime."""
    ref = datetime(2026, 9, 12, 9, 0, tzinfo=UTC)
    seen_urls: list[str] = []

    current_payload = {
        "currentTime": ref.isoformat().replace("+00:00", "Z"),
        "temperature": {"degrees": 18.4, "unit": "CELSIUS"},
        "feelsLikeTemperature": {"degrees": 17.9, "unit": "CELSIUS"},
        "airPressure": {"meanSeaLevelMillibars": 1018.2},
        "cloudCover": 45,
        "precipitation": {"qpf": {"quantity": 0.2, "unit": "MILLIMETERS"}},
        "wind": {"gust": {"value": 21.0}},
        "relativeHumidity": 64,
    }
    history_payload = {
        "historyHours": [
            {
                "interval": {"startTime": (ref - timedelta(hours=h)).isoformat().replace("+00:00", "Z")},
                "temperature": {"degrees": 16.0 + 0.3 * h},
                "feelsLikeTemperature": {"degrees": 15.5 + 0.3 * h},
                "airPressure": {"meanSeaLevelMillibars": 1020.0 + 0.4 * h},
                "cloudCover": 40,
                "precipitation": {"qpf": {"quantity": 0.0}},
                "wind": {"gust": {"value": 15.0 + h}},
                "relativeHumidity": 66,
            }
            for h in range(1, 7)
        ]
    }

    class _FakeResponse:
        def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
            self.status_code = status_code
            self._payload = payload
            self.text = ""

        def json(self) -> dict[str, Any]:
            return self._payload

    class _FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, *, params: dict[str, str], headers: dict[str, str]) -> _FakeResponse:
            assert headers["Authorization"] == "Bearer test-adc-token"
            assert headers["X-Goog-User-Project"] == "barogroove-test"
            seen_urls.append(url)
            if url == _CURRENT_URL:
                return _FakeResponse(200, current_payload)
            if url == _HISTORY_URL:
                assert params["hours"] == "24"
                return _FakeResponse(200, history_payload)
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    fallback = FixtureWeatherSource()
    src = GoogleWeatherSource(
        settings=Settings(weather_offline=False, gcp_project="barogroove-test"),
        fallback=fallback,  # type: ignore[arg-type]
    )
    assert src.name == "google_weather"
    assert isinstance(src, WeatherSource)
    monkeypatch.setattr(
        src,
        "_get_adc_headers",
        lambda: {"Authorization": "Bearer test-adc-token", "X-Goog-User-Project": "barogroove-test"},
    )

    coords = Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels")
    win = await src.window(coords, ref)

    assert win.source == "google-weather"
    assert win.stale is False
    assert win.now.temperature_2m == pytest.approx(18.4)
    assert win.now.pressure_msl == pytest.approx(1018.2)
    assert win.daylight_seconds is not None and win.daylight_seconds > 40000.0
    assert win.daylight_seconds_yesterday is not None and win.daylight_seconds_yesterday > 40000.0
    assert set(seen_urls) == {_CURRENT_URL, _HISTORY_URL}
    assert len(win.history) >= 7


@pytest.mark.asyncio
async def test_google_weather_source_honors_weather_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """When settings.weather_offline is True, GoogleWeatherSource skips ADC & network."""
    fallback = FixtureWeatherSource()
    src = GoogleWeatherSource(
        settings=Settings(weather_offline=True),
        fallback=fallback,  # type: ignore[arg-type]
    )

    def _boom() -> dict[str, str] | None:
        raise AssertionError("_get_adc_headers must not be called when weather_offline=True")

    monkeypatch.setattr(src, "_get_adc_headers", _boom)

    coords = Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels")
    win = await src.window(coords, datetime(2026, 9, 12, 9, 0, tzinfo=UTC))
    assert win.source != "google-weather"
    assert win.now.temperature_2m is not None


@pytest.mark.asyncio
async def test_gcp_auth_token_cache_and_monkeypatch_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shared GCP ADC cache caches tokens across calls and invalidates on monkeypatch."""
    reset_gcp_token_cache()

    calls = {"count": 0}

    class _Creds:
        def __init__(self, tok: str) -> None:
            self.token = tok
            self.valid = True

        def refresh(self, req: Any) -> None:
            self.valid = True

    def _fake_default_v1(scopes: list[str] | None = None) -> tuple[Any, str]:
        calls["count"] += 1
        return _Creds("tok-v1"), "proj-v1"

    def _fake_default_v2(scopes: list[str] | None = None) -> tuple[Any, str]:
        calls["count"] += 1
        return _Creds("tok-v2"), "proj-v2"

    fake_google = types.ModuleType("google")
    fake_auth = types.ModuleType("google.auth")
    fake_transport = types.ModuleType("google.auth.transport")
    fake_requests = types.ModuleType("google.auth.transport.requests")
    fake_requests.Request = lambda: object()  # type: ignore[attr-defined]
    fake_auth.default = _fake_default_v1  # type: ignore[attr-defined]
    fake_auth.transport = fake_transport  # type: ignore[attr-defined]
    fake_transport.requests = fake_requests  # type: ignore[attr-defined]
    fake_google.auth = fake_auth  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.auth", fake_auth)
    monkeypatch.setitem(sys.modules, "google.auth.transport", fake_transport)
    monkeypatch.setitem(sys.modules, "google.auth.transport.requests", fake_requests)

    # First call populates cache; second call hits cache without invoking google.auth.default again.
    tok1, proj1 = get_gcp_adc_token()
    tok2, proj2 = get_gcp_adc_token()
    assert (tok1, proj1) == ("tok-v1", "proj-v1")
    assert (tok2, proj2) == ("tok-v1", "proj-v1")
    assert calls["count"] == 1

    # Monkeypatching google.auth.default invalidates cache automatically via id() check.
    fake_auth.default = _fake_default_v2  # type: ignore[attr-defined]
    headers = get_gcp_adc_headers()
    assert headers == {"Authorization": "Bearer tok-v2", "X-Goog-User-Project": "proj-v2"}
    assert calls["count"] == 2

    # Async wrapper uses asyncio.to_thread and honors explicit project_id override.
    async_headers = await get_gcp_adc_headers_async(project_id="override-proj")
    assert async_headers == {"Authorization": "Bearer tok-v2", "X-Goog-User-Project": "override-proj"}
    assert calls["count"] == 2

    reset_gcp_token_cache()
