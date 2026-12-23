"""Targeted contract & tenancy tests for BAROGROOVE v2 Svelte-to-FastAPI fixes."""

from __future__ import annotations

import types
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.almanac.firestore_store import FirestoreAlmanac
from backend.app.almanac.memory_store import MemoryAlmanac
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
from backend.app.main import create_app
from backend.app.routes.share import reset_share_rate_limiter, set_share_rate_limiter


def _make_playlist(playlist_id: str, user_id: str) -> Playlist:
    sky = SkyVector(
        pressure_trend_6h=-0.75,
        pressure_norm_deviation=-0.35,
        golden_hour_proximity=0.5,
        gust_variance=0.4,
        cloud_depth=0.8,
        precip_intensity=0.25,
        coordinates=Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels"),
    )
    sonic = SonicVector(
        valence=0.4,
        energy=0.5,
        tempo=0.45,
        acousticness=0.5,
        density=0.45,
        grit=0.4,
        spatiality=0.7,
    )
    return Playlist(
        id=playlist_id,
        title="Synthetic Rain Set",
        tracks=[
            ScoredTrack(
                track=Track(title="Track One", artist="Artist One"),
                score=0.9,
                position=1,
            )
        ],
        sky=sky,
        sonic_target=sonic,
        theme_id="petrichor",
        genre_id="krautrock",
        rationale=Rationale(headline="Falling barometer.", body="Steady motorik."),
        created_at=datetime(2026, 3, 14, 17, 5, tzinfo=UTC),
        user_id=user_id,
        coordinates=Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels"),
    )


def test_forge_stays_private_on_create_and_requires_owner_auth_to_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_share_rate_limiter(None)
    reset_share_rate_limiter()
    store = MemoryAlmanac()
    monkeypatch.setattr(get_container(), "almanac", lambda: store)
    client = TestClient(create_app(Settings(environment="local", weather_offline=True)))

    # 1. Forge as Alice -> created private by default
    forge_res = client.post(
        "/api/forge",
        json={"theme_id": "petrichor", "length": 5, "sink": "m3u"},
        headers={"X-Barogroove-User": "alice-123"},
    )
    assert forge_res.status_code == 200
    pid = forge_res.json()["playlist"]["id"]

    # Private before publishing -> /share/{pid} returns 404
    assert client.get(f"/share/{pid}").status_code == 404

    # 2. Unauthenticated publish attempt -> 401
    unauth = client.post(f"/api/forge/{pid}/share")
    assert unauth.status_code == 401
    assert client.get(f"/share/{pid}").status_code == 404

    # 3. Different user (Bob) publish attempt -> 404, still private
    wrong_owner = client.post(
        f"/api/forge/{pid}/share",
        headers={"X-Barogroove-User": "bob-456"},
    )
    assert wrong_owner.status_code == 404
    assert client.get(f"/share/{pid}").status_code == 404

    # 4. Owner (Alice) publishes -> 200, then /share/{pid} and postcard.svg return 200
    pub = client.post(
        f"/api/forge/{pid}/share",
        headers={"X-Barogroove-User": "alice-123"},
    )
    assert pub.status_code == 200
    assert pub.json() == {
        "ok": True,
        "playlist_id": pid,
        "public": True,
        "share_path": f"/share/{pid}",
    }

    share_page = client.get(f"/share/{pid}")
    assert share_page.status_code == 200
    assert "alice-123" not in share_page.text
    assert client.get(f"/share/{pid}/postcard.svg").status_code == 200


def test_share_forge_fails_closed_in_prod_when_unauthenticated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = MemoryAlmanac()
    monkeypatch.setattr(get_container(), "almanac", lambda: store)
    prod_client = TestClient(create_app(Settings(environment="prod", weather_offline=True)))

    res = prod_client.post(
        "/api/forge/some-id/share",
        headers={"X-Barogroove-User": "alice-123"},
    )
    assert res.status_code == 401


@pytest.mark.asyncio
async def test_firestore_almanac_keeps_create_private_and_publishes_via_set_public(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_share_rate_limiter(None)
    reset_share_rate_limiter()

    class _FakeForgesRepo:
        def __init__(self) -> None:
            self.docs: dict[str, dict[str, Any]] = {}

        async def create(self, playlist: Playlist, *, public: bool = False) -> str:
            doc = playlist.model_dump(mode="json")
            doc["public"] = bool(public)
            self.docs[playlist.id] = doc
            return playlist.id

        async def get(self, playlist_id: str) -> dict[str, Any] | None:
            return self.docs.get(playlist_id)

        async def set_public(self, playlist_id: str, user_id: str, public: bool) -> bool:
            doc = self.docs.get(playlist_id)
            if doc is None or doc.get("user_id") != user_id:
                return False
            doc["public"] = bool(public)
            return True

    class _FakeUsersRepo:
        async def upsert_profile(self, uid: str, **_: Any) -> bool:
            return True

    repos = types.SimpleNamespace(forges=_FakeForgesRepo(), users=_FakeUsersRepo())
    store = FirestoreAlmanac(types.SimpleNamespace(has_firestore=True), repositories=repos)

    pl = _make_playlist("fs-share-1", "alice-fs")
    await store.record_forge(pl)
    assert repos.forges.docs["fs-share-1"]["public"] is False

    monkeypatch.setattr(get_container(), "almanac", lambda: store)
    client = TestClient(create_app(Settings(environment="local", weather_offline=True)))

    assert client.get("/share/fs-share-1").status_code == 404
    assert (
        client.post("/api/forge/fs-share-1/share", headers={"X-Barogroove-User": "bob-fs"}).status_code == 404
    )
    assert repos.forges.docs["fs-share-1"]["public"] is False

    ok = client.post("/api/forge/fs-share-1/share", headers={"X-Barogroove-User": "alice-fs"})
    assert ok.status_code == 200
    assert repos.forges.docs["fs-share-1"]["public"] is True
    assert client.get("/share/fs-share-1").status_code == 200


def test_almanac_feedback_and_telemetry_surface_wire_contracts() -> None:
    client = TestClient(create_app(Settings(environment="local", weather_offline=True)))

    bad_fb = client.post(
        "/api/almanac/feedback",
        json={"playlist_id": "pl-1", "track_key": "k-1", "signal": "love"},
        headers={"X-Barogroove-User": "user-123"},
    )
    assert bad_fb.status_code == 422

    good_fb = client.post(
        "/api/almanac/feedback",
        json={"playlist_id": "pl-1", "track_key": "k-1", "signal": "loved"},
        headers={"X-Barogroove-User": "user-123"},
    )
    assert good_fb.status_code == 200
    assert good_fb.json()["recorded"] is True

    surf = client.get("/api/surfaces/telemetry")
    assert surf.status_code == 200
    msgs = surf.json()
    udm = next(m["updateDataModel"] for m in msgs if "updateDataModel" in m)
    assert "contents" in udm
    assert isinstance(udm["contents"]["telemetry"]["entries"], list)
