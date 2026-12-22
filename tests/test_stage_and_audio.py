"""Tests for 1-shot Stage bootstrap, cached audio preview resolver, and non-empty forge fallback."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.container import get_container, reset_container
from backend.app.contracts import GenreCorridor, SkyVector, TasteVector, Theme
from backend.app.errors import DegradationLedger
from backend.app.forge.candidates import gather_candidates
from backend.app.main import create_app
from backend.app.routes.audio import _AUDIO_PREVIEW_CACHE
from backend.app.routes.stage import _STAGE_INIT_CACHE
from backend.app.sonic.corridors import get_corridor
from backend.app.sonic.themes import get_theme


class _EmptyLiveOracle:
    """Simulates a live Last.fm oracle returning 0 tracks."""

    async def taste_vector(self, user: str) -> TasteVector:
        return TasteVector.empty()

    async def candidates(
        self,
        *,
        taste: TasteVector | None = None,
        seed_tags: list[str] | tuple[str, ...] = (),
        corridor: GenreCorridor | None = None,
        limit: int = 100,
    ) -> list[Any]:
        return []


def test_gather_candidates_falls_back_to_seed_corpus_when_enabled() -> None:
    ledger = DegradationLedger()
    theme: Theme = get_theme("petrichor")
    corridor: GenreCorridor = get_corridor("any")

    empty_pool = asyncio.run(
        gather_candidates(
            oracle=_EmptyLiveOracle(),  # type: ignore[arg-type]
            theme=theme,
            corridor=corridor,
            taste=TasteVector.empty(),
            limit=60,
            ledger=ledger,
            allow_seed_fallback=False,
        )
    )
    assert empty_pool == []

    ledger2 = DegradationLedger()
    fallback_pool = asyncio.run(
        gather_candidates(
            oracle=_EmptyLiveOracle(),  # type: ignore[arg-type]
            theme=theme,
            corridor=corridor,
            taste=TasteVector.empty(),
            limit=60,
            ledger=ledger2,
            allow_seed_fallback=True,
        )
    )
    assert len(fallback_pool) >= 12
    assert any("seed corpus" in note for note in ledger2.as_list())


def test_stage_init_returns_playable_bundle_and_caches_anonymous() -> None:
    _STAGE_INIT_CACHE.clear()
    reset_container()
    settings = Settings(environment="local", weather_offline=True)
    client = TestClient(create_app(settings))

    first = client.get("/api/stage/init?length=10&geocache_id=hosier_lane_melbourne")
    assert first.status_code == 200
    body = first.json()
    assert body["cached"] is False
    assert body["geocache"]["id"] == "hosier_lane_melbourne"
    assert len(body["geocaches"]) == 15
    assert len(body["themes"]) == 8
    assert len(body["genres"]) >= 5
    assert len(body["playlist"]["tracks"]) == 10
    assert isinstance(SkyVector(**body["sky"]["vector"]), SkyVector)
    assert "classification" in body["forecast"]

    second = client.get("/api/stage/init?length=10&geocache_id=hosier_lane_melbourne")
    assert second.status_code == 200
    assert second.json()["cached"] is True

    scenario_res = client.get("/api/stage/init?scenario=front_collapse&length=8")
    assert scenario_res.status_code == 200
    assert len(scenario_res.json()["playlist"]["tracks"]) == 8
    reset_container()


def test_forge_demo_never_returns_zero_tracks_even_if_oracle_empty(monkeypatch: Any) -> None:
    reset_container()
    settings = Settings(environment="local", weather_offline=True)
    app = create_app(settings)
    container = get_container()
    monkeypatch.setattr(container, "_cache", {})
    container._cache["oracle"] = _EmptyLiveOracle()

    client = TestClient(app)
    res = client.get("/api/forge/demo?length=12")
    assert res.status_code == 200
    payload = res.json()
    assert len(payload["playlist"]["tracks"]) == 12
    assert any("seed corpus" in note for note in payload["degraded"])
    reset_container()


def test_audio_preview_offline_honest_miss_and_validation() -> None:
    _AUDIO_PREVIEW_CACHE.clear()
    settings = Settings(environment="local", weather_offline=True)
    client = TestClient(create_app(settings))

    bad = client.get("/api/audio/preview?artist=%20%20&title=Reckoner")
    assert bad.status_code == 422

    miss = client.get("/api/audio/preview?artist=Radiohead&title=Reckoner")
    assert miss.status_code == 200
    data = miss.json()
    assert data["ok"] is False
    assert data["source"] == "none"
    assert data["preview_url"] is None


def test_audio_preview_itunes_hit_deezer_fallback_and_lru_cache(monkeypatch: Any) -> None:
    import backend.app.routes.audio as audio_mod

    _AUDIO_PREVIEW_CACHE.clear()
    settings = Settings(environment="local", weather_offline=False)
    client = TestClient(create_app(settings))

    calls: list[str] = []

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
            self.status_code = status_code
            self._payload = payload

        def json(self) -> dict[str, Any]:
            return self._payload

    class _FakeClient:
        async def get(self, url: str, params: dict[str, str] | None = None, timeout: Any = None) -> _FakeResp:
            calls.append(url)
            if "itunes.apple.com" in url:
                term = (params or {}).get("term", "")
                if "FallbackBand" in term:
                    return _FakeResp(200, {"results": []})
                return _FakeResp(
                    200,
                    {
                        "results": [
                            {
                                "artistName": "Radiohead",
                                "trackName": "Reckoner",
                                "previewUrl": "https://audio-ssl.itunes.apple.com/reckoner.m4a",
                                "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/100x100bb.jpg",
                                "trackViewUrl": "https://music.apple.com/us/album/reckoner/1",
                                "trackTimeMillis": 290000,
                            }
                        ]
                    },
                )
            return _FakeResp(
                200,
                {
                    "data": [
                        {
                            "title": "Deep Song",
                            "duration": 215,
                            "link": "https://www.deezer.com/track/42",
                            "preview": "http://cdns-preview-d.dzcdn.net/stream/c-42.mp3",
                            "artist": {"name": "FallbackBand"},
                            "album": {"cover_medium": "https://e-cdns-images.dzcdn.net/images/cover/42.jpg"},
                        }
                    ]
                },
            )

    async def _fake_get_client(_settings: Any = None) -> _FakeClient:
        return _FakeClient()

    monkeypatch.setattr(audio_mod, "get_client", _fake_get_client)

    hit1 = client.get("/api/audio/preview?artist=Radiohead&title=Reckoner")
    assert hit1.status_code == 200
    d1 = hit1.json()
    assert d1["ok"] is True
    assert d1["source"] == "itunes"
    assert d1["cached"] is False
    assert d1["artwork_url"].endswith("300x300bb.jpg")
    assert len(calls) == 1

    hit2 = client.get("/api/audio/preview?artist=radiohead&title=reckoner")
    assert hit2.status_code == 200
    assert hit2.json()["cached"] is True
    assert len(calls) == 1

    fb = client.get("/api/audio/preview?artist=FallbackBand&title=Deep%20Song")
    assert fb.status_code == 200
    dfb = fb.json()
    assert dfb["ok"] is True
    assert dfb["source"] == "deezer"
    assert dfb["preview_url"] == "https://cdns-preview-d.dzcdn.net/stream/c-42.mp3"
    assert dfb["duration_ms"] == 215000
