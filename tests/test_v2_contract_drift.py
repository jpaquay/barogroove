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


@pytest.mark.asyncio
async def test_scrobbles_sync_auto_resolves_paired_handle_and_surfaces_lastfm_error_33(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sync resolves paired Last.fm handle when omitted and surfaces error 33 honestly."""
    import io
    import json
    import urllib.error

    from backend.app.almanac import scrobbles
    from backend.app.routes import pairing

    scrobbles.reset_corpus_caches()
    monkeypatch.delenv("BG_WEATHER_OFFLINE", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(scrobbles, "_resolve_lastfm_api_key", lambda: "fake-key")
    monkeypatch.setattr(scrobbles, "_get_gcp_token", lambda: None)
    monkeypatch.setattr(
        scrobbles,
        "fetch_firestore_summary",
        lambda user_id=None, **_kw: (
            {
                "user_id": "uid-paired-1",
                "lastfm_user": "alice_paired",
                "total_scrobbles": 4200,
                "unique_tracks_count": 900,
                "unique_artists_count": 300,
                "loved_tracks_count": 39,
                "loved_scrobbles_count": 1531,
                "last_scrobble_uts": 1796036276,
                "last_scrobble_at": "2026-11-30T10:57:56Z",
                "top_tracks_overall": [
                    {
                        "id": "t1",
                        "title": "Rain Track",
                        "artist": "Rain Artist",
                        "play_count": 42,
                        "weather_theme": "petrichor",
                    }
                ],
                "weather_affinity": [
                    {"theme_id": "petrichor", "label": "Petrichor", "percentage": 100.0, "plays": 4200}
                ],
            }
            if user_id == "uid-paired-1"
            else None
        ),
    )

    def _raise_pro_required(_req: Any, timeout: float = 10.0) -> Any:
        err_body = json.dumps(
            {
                "error": 33,
                "message": "Pro Required - The owner of this API key must have an active Pro subscription",
            }
        ).encode("utf-8")
        raise urllib.error.HTTPError(
            url="https://ws.audioscrobbler.com/2.0/",
            code=403,
            msg="Forbidden",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(err_body),
        )

    monkeypatch.setattr(scrobbles.urllib.request, "urlopen", _raise_pro_required)

    async def _fake_paired(uid: str | None, provider: str) -> str | None:
        if uid == "uid-paired-1" and provider == "lastfm":
            return "alice_paired"
        return None

    monkeypatch.setattr(pairing, "_get_paired_account", _fake_paired)

    # Cold-start hydration loads the user's personal Firestore summary without hitting data/scrobbles/
    corpus_idx = scrobbles._load_user_corpus_index("uid-paired-1")
    assert corpus_idx is not None
    assert corpus_idx.is_seed_corpus is False
    assert corpus_idx.catalog_dicts[0]["artist"] == "Rain Artist"

    client = TestClient(create_app(Settings(environment="local", weather_offline=False)))
    # Unpaired user without query param -> still 422
    unpaired = client.post("/api/almanac/scrobbles/sync", headers={"X-Barogroove-User": "uid-unpaired"})
    assert unpaired.status_code == 422

    # Paired user without query param -> resolves alice_paired and reports Pro Required cleanly
    res = client.post("/api/almanac/scrobbles/sync", headers={"X-Barogroove-User": "uid-paired-1"})
    assert res.status_code == 200
    body = res.json()
    assert body["cache_status"] == "WAREHOUSE_REFRESH_LASTFM_PRO_REQUIRED"
    assert "Error 33 (Pro Required)" in (body["sync_warning"] or "")
    assert body["analytics"]["loved_tracks_count"] == 39
    assert body["analytics"]["loved_scrobbles_count"] == 1531
    assert body["analytics"]["lastfm_username"] == "alice_paired"

    dash = client.get(
        "/api/dataviz/dashboard",
        headers={"Authorization": "Bearer dev:uid-paired-1"},
    )
    assert dash.status_code == 200
    stats = dash.json()["summary_stats"]
    assert stats["total_scrobbles_analyzed"] == 4200
    assert stats["loved_tracks_count"] == 39
    assert stats["loved_scrobbles_count"] == 1531
    assert stats["last_scrobble_at"] == "2026-11-30T10:57:56Z"
    assert stats["is_seed_corpus"] is False
    scrobbles.clear_user_corpus("uid-paired-1")
    scrobbles.reset_corpus_caches()


def test_audio_preview_resolves_spotify_embed_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    """/api/audio/preview returns spotify_uri + spotify_embed_url even when 30s audio is absent."""
    from backend.app.routes import audio

    audio._AUDIO_PREVIEW_CACHE.clear()

    async def _no_sample(*_args: Any, **_kwargs: Any) -> Any:
        return None

    async def _fake_spotify_uri(*_args: Any, **_kwargs: Any) -> str:
        return "spotify:track:4uLU6hMCjMI75M1A2tKUQC"

    monkeypatch.setattr(audio, "_lookup_itunes", _no_sample)
    monkeypatch.setattr(audio, "_lookup_deezer", _no_sample)
    monkeypatch.setattr(audio, "_lookup_spotify_track_uri", _fake_spotify_uri)

    client = TestClient(create_app(Settings(environment="local", weather_offline=False)))
    res = client.get("/api/audio/preview?artist=J+Dilla&title=Nothing+Like+This")
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["spotify_uri"] == "spotify:track:4uLU6hMCjMI75M1A2tKUQC"
    assert body["spotify_embed_url"] == "https://open.spotify.com/embed/track/4uLU6hMCjMI75M1A2tKUQC"
    audio._AUDIO_PREVIEW_CACHE.clear()


@pytest.mark.asyncio
async def test_scrobbles_sync_merges_spotify_liked_tracks_on_lastfm_error_33(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When Last.fm returns error 33, paired Spotify /me/tracks still syncs liked tracks."""
    import io
    import json
    import urllib.error

    from backend.app.almanac import scrobbles

    scrobbles.reset_corpus_caches()
    monkeypatch.delenv("BG_WEATHER_OFFLINE", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(scrobbles, "_resolve_lastfm_api_key", lambda: "fake-key")
    monkeypatch.setattr(scrobbles, "_get_gcp_token", lambda: None)
    monkeypatch.setattr(scrobbles, "fetch_firestore_summary", lambda **_kw: None)

    def _fake_urlopen(req_or_url: Any, timeout: float = 10.0) -> Any:
        url = req_or_url if isinstance(req_or_url, str) else req_or_url.full_url
        if "ws.audioscrobbler.com" in url:
            err_body = json.dumps({"error": 33, "message": "Pro Required"}).encode("utf-8")
            raise urllib.error.HTTPError(
                url=url,
                code=403,
                msg="Forbidden",
                hdrs=None,  # type: ignore[arg-type]
                fp=io.BytesIO(err_body),
            )
        if "api.spotify.com/v1/me/tracks" in url:

            class _Resp:
                def __init__(self, payload: dict[str, Any]) -> None:
                    self._b = json.dumps(payload).encode("utf-8")

                def read(self) -> bytes:
                    return self._b

                def __enter__(self) -> _Resp:
                    return self

                def __exit__(self, *_a: Any) -> None:
                    return None

            return _Resp(
                {
                    "total": 250,
                    "items": [
                        {
                            "added_at": "2026-12-20T18:00:00Z",
                            "track": {
                                "name": "Donuts (Outro)",
                                "uri": "spotify:track:1111111111111111111111",
                                "artists": [{"name": "J Dilla"}],
                                "album": {"name": "Donuts"},
                            },
                        }
                    ],
                    "next": None,
                }
            )
        err_rp = json.dumps({"error": {"status": 403, "message": "Forbidden"}}).encode("utf-8")
        raise urllib.error.HTTPError(url=url, code=403, msg="Forbidden", hdrs=None, fp=io.BytesIO(err_rp))  # type: ignore[arg-type]

    monkeypatch.setattr(scrobbles.urllib.request, "urlopen", _fake_urlopen)

    synced = await scrobbles.sync_scrobbles_from_lastfm(
        "uid-spotify-sync",
        lastfm_username="alice_lfm",
        spotify_access_token="sp-access-tok",
    )
    assert synced.cache_status == "SPOTIFY_SYNC_LASTFM_PRO_REQUIRED"
    assert synced.delta_added >= 1
    assert synced.loved_tracks_count == 250
    assert "250 liked tracks" in (synced.sync_warning or "")
    assert any(s.spotify_uri == "spotify:track:1111111111111111111111" for s in synced.scrobbles)
    scrobbles.clear_user_corpus("uid-spotify-sync")
    scrobbles.reset_corpus_caches()


def test_discover_capabilities_and_identify_contracts(monkeypatch: pytest.MonkeyPatch) -> None:
    """/api/discover/capabilities & /identify support paste-to-forge, Gemini hum audio, and prod auth."""
    from backend.app.routes import discover

    client = TestClient(create_app(Settings(environment="local", weather_offline=True)))
    caps = client.get("/api/discover/capabilities")
    assert caps.status_code == 200
    assert caps.json()["google_hum_companion"] is True

    # Paste mode (SoundHound / Google Hum-to-Search copy-paste) forges a setlist
    paste_res = client.post(
        "/api/discover/identify",
        json={"mode": "paste", "query_text": "Boards of Canada - Roygbiv", "auto_forge": True, "length": 5},
        headers={"Authorization": "Bearer dev:alice-123"},
    )
    assert paste_res.status_code == 200
    pdata = paste_res.json()
    assert pdata["recognized"] is True
    assert pdata["artist"] == "Boards of Canada"
    assert pdata["title"] == "Roygbiv"
    assert len(pdata["forge_result"]["playlist"]["tracks"]) == 5

    # Audio hum mode with mocked Vertex AI response
    monkeypatch.setattr(discover, "get_gcp_adc_token", lambda: ("fake-gcp-tok", "example-gcp-project"))
    monkeypatch.setattr(
        discover,
        "call_vertex_gemini4_json",
        lambda **_kw: {
            "recognized": True,
            "artist": "Portishead",
            "title": "Roads",
            "confidence": 0.91,
            "estimated_bpm": 88.0,
            "recommended_theme_id": "nordic_fog",
            "recommended_genre_id": "electronic-mist",
            "mood_summary": "Hazy 88 BPM trip-hop torch ballad.",
            "seed_tracks": ["Portishead - Roads"],
            "_resolved_model": "gemini-helium",
        },
    )
    live_client = TestClient(create_app(Settings(environment="local", weather_offline=False)))
    hum_res = live_client.post(
        "/api/discover/identify",
        json={
            "mode": "hum",
            # Valid WebM/EBML header (\x1a\x45\xdf\xa3) + synthetic bytes
            "audio_base64": "GkXfo2Zha2UtYXVkaW8tYnl0ZXM=",
            "audio_mime_type": "audio/webm",
            "auto_forge": False,
        },
        headers={"Authorization": "Bearer dev:alice-123"},
    )
    assert hum_res.status_code == 200
    hdata = hum_res.json()
    assert hdata["recognized"] is True
    assert hdata["artist"] == "Portishead"
    assert hdata["estimated_bpm"] == 88.0
    assert hdata["recommended_theme_id"] == "nordic_fog"

    # Prod fail-closed auth
    prod_client = TestClient(create_app(Settings(environment="prod", weather_offline=True)))
    assert (
        prod_client.post("/api/discover/identify", json={"mode": "paste", "query_text": "x - y"}).status_code
        == 401
    )
