"""Regression tests for Phase 2 backend security, tenancy, crypto, rules, and performance fixes."""

from __future__ import annotations

import asyncio
import base64
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from backend.app.almanac import data_qna
from backend.app.almanac.seed_corpus import SEED_CORPUS_HANDLE
from backend.app.config import Settings
from backend.app.contracts import Coordinates, ForgeRequest, GenreCorridor, SkyVector, TasteVector, Theme, WeatherObservation, WeatherWindow
from backend.app.errors import BarogrooveError, DegradationLedger, OracleUnavailable
from backend.app.firebase import auth as auth_mod
from backend.app.gemini_client import validate_advisor_inputs
from backend.app.http import UpstreamError, reset_client
from backend.app.lastfm.client import LastfmClient
from backend.app.main import create_app
from backend.app.middleware.rate_limit import RateLimitMiddleware, TokenBucketLimiter, _client_key
from backend.app.routes import pairing, share
from backend.app.security.durable_store import FirestoreTTLStore
from backend.app.sky.cache import WeatherWindowCache
from backend.app.sky.google_weather import _CURRENT_URL, _HISTORY_URL, GoogleWeatherSource

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# P0-1: OSS Safeguard for IAM Allowlist & Deploy Pipeline
# ---------------------------------------------------------------------------


class TestIamAllowlistFailClosed:
    @pytest.mark.parametrize("env", ["prod", "dev", "production", "staging"])
    def test_unset_or_placeholder_allowlist_fails_closed_outside_local(self, env: str) -> None:
        assert auth_mod.get_allowed_iam_users(SimpleNamespace(environment=env, allowed_iam_users="")) == frozenset()
        assert (
            auth_mod.get_allowed_iam_users(
                SimpleNamespace(environment=env, allowed_iam_users="operator@example.com,owner@example.com")
            )
            == frozenset()
        )

    @pytest.mark.parametrize("env", ["local", "test"])
    def test_local_and_test_preserve_placeholder_fallback(self, env: str) -> None:
        allowed = auth_mod.get_allowed_iam_users(SimpleNamespace(environment=env, allowed_iam_users=""))
        assert "maintainer@example.com" in allowed

    def test_deploy_manifests_preserve_placeholders_and_have_iam_gate(self) -> None:
        cloudrun_text = (REPO_ROOT / "deploy/cloudrun.yaml").read_text(encoding="utf-8")
        cloudbuild_text = (REPO_ROOT / "deploy/cloudbuild.yaml").read_text(encoding="utf-8")
        deploy_sh_text = (REPO_ROOT / "deploy/deploy.sh").read_text(encoding="utf-8")

        assert "__PROJECT_ID__" in cloudrun_text
        assert "__PROJECT_NUMBER__" in cloudrun_text
        assert "__IMAGE_URL__" in cloudrun_text
        assert 'minScale: "0"' in cloudrun_text
        assert "BG_ALLOWED_IAM_USERS" not in cloudrun_text
        assert "@gmail.com" not in cloudrun_text
        assert "_ALLOWED_IAM_USERS" in cloudbuild_text
        assert "_ALLOW_EMPTY_IAM_ALLOWLIST" in cloudbuild_text
        assert "--allow-empty-iam-allowlist" in deploy_sh_text

        res = subprocess.run(
            ["bash", "-n", str(REPO_ROOT / "deploy/deploy.sh")],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert res.returncode == 0, res.stderr


# ---------------------------------------------------------------------------
# P0-2: Advisor & DataViz Identity + Hardcoded Handle + Coordinates Fix
# ---------------------------------------------------------------------------


class TestAdvisorAndDataVizTenancyAndCoordinates:
    @pytest.mark.asyncio
    async def test_advisor_ignores_body_user_id_passes_coordinates_and_avoids_hardcoded_handle(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.app.advisor.engine import AdvisorEngine, AdvisorLiveRequest

        captured_reqs: list[ForgeRequest] = []

        class _FakeForge:
            async def forge(self, req: ForgeRequest) -> Any:
                captured_reqs.append(req)
                from backend.app.contracts import ForgeResult, Playlist, Rationale

                pl = Playlist(
                    id="pl-test-1",
                    title="Test Setlist",
                    tracks=[],
                    sky=SkyVector.neutral(),
                    sonic_target=req.coordinates and __import__(
                        "backend.app.contracts", fromlist=["SonicVector"]
                    ).SonicVector.neutral(),
                    theme_id=req.theme_id or "petrichor",
                    genre_id=req.genre_id or "any",
                    rationale=Rationale(headline="Test", body="Body", confidence=0.8),
                    created_at=datetime.now(UTC),
                    user_id=req.user_id,
                    coordinates=req.coordinates,
                )
                return ForgeResult(playlist=pl, degraded=[])

        monkeypatch.setattr(
            "backend.app.advisor.engine.get_container",
            lambda: SimpleNamespace(forge=lambda: _FakeForge()),
        )
        monkeypatch.setattr(
            "backend.app.routes.pairing._get_paired_account",
            AsyncMock(return_value="alice_lastfm"),
        )

        engine = AdvisorEngine()
        req = AdvisorLiveRequest(
            prompt="Teleport to Shimokitazawa in Tokyo and forge a late-night trip-hop set.",
            user_id="victim-bob",
            auto_forge=True,
        )
        res = await engine.execute_turn(req, user_id="alice-uid")
        assert res.forge_result is not None
        assert len(captured_reqs) == 1
        freq = captured_reqs[0]
        assert freq.user_id == "alice-uid"
        assert freq.lastfm_user == "alice_lastfm"
        # Tokyo coords (~35.66, 139.67), NOT Brussels default (50.85, 4.35)
        assert freq.coordinates.latitude < 40.0
        assert freq.coordinates.longitude > 130.0

    @pytest.mark.asyncio
    async def test_dataviz_ignores_body_user_id(self) -> None:
        from backend.app.dataviz.engine import DataVizEngine, DataVizQnARequest

        engine = DataVizEngine()
        req = DataVizQnARequest(question="Which weather theme leads?", user_id="victim-bob")
        res = await engine.answer_question(req, user_id="alice-uid")
        assert res.user_id == "alice-uid"

    def test_advisor_engine_has_no_hardcoded_personal_handle(self) -> None:
        src = (REPO_ROOT / "backend/app/advisor/engine.py").read_text(encoding="utf-8")
        assert "jpaquay" not in src


# ---------------------------------------------------------------------------
# P1-3: Rate Limiter, XFF Spoofing, Bearer Bypass & Share IP
# ---------------------------------------------------------------------------


class TestRateLimiterHardening:
    def test_client_key_ignores_unverified_bearer_and_uses_rightmost_xff(self) -> None:
        from starlette.datastructures import Headers

        scope = {"type": "http", "headers": [(b"authorization", b"Bearer fake-rotating-1"), (b"x-forwarded-for", b"1.1.1.1, 198.51.100.7")]}
        key1 = _client_key(scope, Headers(scope=scope))
        scope2 = {"type": "http", "headers": [(b"authorization", b"Bearer fake-rotating-2"), (b"x-forwarded-for", b"9.9.9.9, 198.51.100.7")]}
        key2 = _client_key(scope2, Headers(scope=scope2))
        assert key1 == "ip:198.51.100.7"
        assert key2 == "ip:198.51.100.7"

        authed_scope = {"type": "http", "headers": [], "state": {"user": SimpleNamespace(uid="alice-uid")}}
        assert _client_key(authed_scope, Headers(scope=authed_scope)) == "uid:alice-uid"

    def test_share_client_ip_uses_rightmost_xff(self) -> None:
        from starlette.requests import Request

        req = Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/share/abc",
                "headers": [(b"x-forwarded-for", b"203.0.113.1, 198.51.100.42")],
            }
        )
        assert share._client_ip(req) == "198.51.100.42"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "path",
        [
            "/api/advisor/live",
            "/api/discover/identify",
            "/api/dataviz/qna",
            "/api/almanac/history",
            "/api/audio/preview",
            "/api/forge",
        ],
    )
    async def test_rate_limiter_enforces_429_on_protected_routes_despite_spoofed_headers(
        self, path: str
    ) -> None:
        async def ok_app(scope: Any, receive: Any, send: Any) -> None:
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        mw = RateLimitMiddleware(
            ok_app,
            enabled=True,
            is_local=False,
            limiter=TokenBucketLimiter(requests_per_minute=60, burst=2),
        )

        statuses: list[int] = []
        for idx in range(3):
            scope = {
                "type": "http",
                "path": path,
                "headers": [
                    (b"authorization", f"Bearer forged-{idx}".encode()),
                    (b"x-forwarded-for", f"10.0.0.{idx}, 198.51.100.88".encode()),
                ],
            }

            async def _receive() -> dict[str, Any]:
                return {"type": "http.request", "body": b""}

            async def _send(msg: dict[str, Any]) -> None:
                if msg["type"] == "http.response.start":
                    statuses.append(msg["status"])

            await mw(scope, _receive, _send)

        assert statuses == [200, 200, 429]


# ---------------------------------------------------------------------------
# P1-4 & Perf #9: Singleflight Weather, GoogleWeather Pooling, Last.fm Circuit Breaker, Health
# ---------------------------------------------------------------------------


class TestWeatherSingleflightAndLastfmCircuitBreaker:
    @pytest.mark.asyncio
    async def test_weather_cache_get_or_fetch_coalesces_concurrent_misses(self) -> None:
        cache = WeatherWindowCache()
        coords = Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels")
        ref = datetime(2026, 9, 12, 9, 0, tzinfo=UTC)
        calls = 0

        async def _fetch() -> WeatherWindow:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.02)
            now_obs = WeatherObservation(time=ref, temperature_2m=18.0, pressure_msl=1013.0)
            win = WeatherWindow(coordinates=coords, generated_at=ref, now=now_obs, history=[now_obs], source="test")
            await cache.set(coords, win, ref)
            return win

        results = await asyncio.gather(
            cache.get_or_fetch(coords, ref, _fetch, namespace="gw"),
            cache.get_or_fetch(coords, ref, _fetch, namespace="gw"),
            cache.get_or_fetch(coords, ref, _fetch, namespace="gw"),
        )
        assert calls == 1
        assert len(results) == 3

    @pytest.mark.asyncio
    async def test_google_weather_skips_open_meteo_when_24h_history_returned(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reset_client()
        ref = datetime(2026, 9, 12, 9, 0, tzinfo=UTC)
        history_payload = {
            "historyHours": [
                {
                    "interval": {"startTime": (ref - timedelta(hours=h)).isoformat().replace("+00:00", "Z")},
                    "temperature": {"degrees": 16.0},
                    "airPressure": {"meanSeaLevelMillibars": 1015.0},
                }
                for h in range(1, 25)
            ]
        }
        current_payload = {
            "currentTime": ref.isoformat().replace("+00:00", "Z"),
            "temperature": {"degrees": 18.0},
            "airPressure": {"meanSeaLevelMillibars": 1015.0},
        }

        class _FakeResp:
            def __init__(self, payload: dict[str, Any]) -> None:
                self.status_code = 200
                self._payload = payload
                self.text = ""

            def json(self) -> dict[str, Any]:
                return self._payload

        class _FakeClient:
            async def get(self, url: str, *, params: dict[str, str], headers: dict[str, str]) -> _FakeResp:
                return _FakeResp(current_payload if url == _CURRENT_URL else history_payload)

        monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: _FakeClient())

        fallback_calls = 0

        class _SpyFallback:
            async def window(self, coords: Coordinates, at: datetime | None = None) -> WeatherWindow:
                nonlocal fallback_calls
                fallback_calls += 1
                raise AssertionError("Open-Meteo fallback should be skipped when 24h Google history present")

        src = GoogleWeatherSource(
            settings=Settings(weather_offline=False, gcp_project="test-proj"),
            fallback=_SpyFallback(),  # type: ignore[arg-type]
        )
        monkeypatch.setattr(
            src,
            "_get_adc_headers",
            lambda: {"Authorization": "Bearer tok", "X-Goog-User-Project": "test-proj"},
        )
        win = await src.window(Coordinates(latitude=50.85, longitude=4.35), ref)
        assert win.source == "google-weather"
        assert fallback_calls == 0
        reset_client()

    @pytest.mark.asyncio
    async def test_lastfm_client_opens_circuit_on_403(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = 0

        async def _fake_get_json(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            raise UpstreamError("lastfm", "403 forbidden", status=403, retryable=False)

        monkeypatch.setattr("backend.app.lastfm.client.get_json", _fake_get_json)
        client = LastfmClient(settings=Settings(lastfm_api_key="test-key"))

        with pytest.raises(OracleUnavailable):
            await client.user_get_top_artists("someone")
        assert client.circuit_open is True
        assert calls == 1

        # Second call fails fast on open circuit without calling get_json
        with pytest.raises(OracleUnavailable, match="circuit open"):
            await client.tag_get_top_tracks("ambient")
        assert calls == 1


# ---------------------------------------------------------------------------
# P1-5: Headers, Cache-Control, Redirect Slashes, and /mcp/
# ---------------------------------------------------------------------------


class TestMiddlewareHeadersCacheAndMcp:
    def test_public_catalog_cache_headers_and_redirect_slashes_disabled(self) -> None:
        app = create_app(Settings(environment="local", weather_offline=True, mcp_enabled=True))
        assert app.router.redirect_slashes is False
        with TestClient(app) as client:
            for path in ("/api/themes", "/api/genres", "/api/sky/geocaches"):
                r = client.get(path)
                assert r.status_code == 200
                assert r.headers.get("Cache-Control") == "public, max-age=3600"
            r_rand = client.get("/api/sky/geocaches?random=true")
            assert r_rand.status_code == 200
            assert "no-store" in (r_rand.headers.get("Cache-Control") or "")

            # /mcp/ must NOT 307 redirect to http://...
            r_mcp_slash = client.post("/mcp/", json={}, follow_redirects=False)
            assert r_mcp_slash.status_code == 401


# ---------------------------------------------------------------------------
# P2-6..P2-9 & P3-10: DataQnA Scoping, Audio Magic, Durable Store Txn, HKDF, Rules
# ---------------------------------------------------------------------------


class TestTenancyAudioCryptoStoreAndRules:
    def test_data_qna_cache_is_isolated_per_user(self) -> None:
        data_qna.clear_qna_cache()
        req = data_qna.DataQnARequest(question="What is my top artist?")
        k_alice = data_qna._normalize_question_key(req.question, user_id="alice-uid")
        k_bob = data_qna._normalize_question_key(req.question, user_id="bob-uid")
        assert k_alice != k_bob

    def test_validate_advisor_inputs_rejects_non_audio_magic_bytes(self) -> None:
        fake_html_b64 = base64.b64encode(b"<html><script>alert(1)</script></html>").decode("ascii")
        with pytest.raises(BarogrooveError, match="audio container signature"):
            validate_advisor_inputs(None, fake_html_b64, "audio/webm")

        valid_wav_b64 = base64.b64encode(b"RIFF\x24\x00\x00\x00WAVEfmt ").decode("ascii")
        _, clean_audio, mime = validate_advisor_inputs(None, valid_wav_b64, "audio/wav")
        assert clean_audio == valid_wav_b64
        assert mime == "audio/wav"

    @pytest.mark.asyncio
    async def test_firestore_ttl_store_supports_async_wrappers_and_single_use_pop(self) -> None:
        backing: dict[str, dict[str, Any]] = {}

        class _Snap:
            def __init__(self, doc_id: str, data: dict[str, Any] | None) -> None:
                self.id = doc_id
                self._data = dict(data) if data is not None else None
                self.exists = data is not None

            def to_dict(self) -> dict[str, Any] | None:
                return dict(self._data) if self._data is not None else None

        class _Ref:
            def __init__(self, doc_id: str) -> None:
                self._id = doc_id

            def get(self, transaction: Any = None) -> _Snap:
                return _Snap(self._id, backing.get(self._id))

            def set(self, data: dict[str, Any]) -> None:
                backing[self._id] = dict(data)

            def delete(self) -> None:
                backing.pop(self._id, None)

        class _Col:
            def document(self, doc_id: str) -> _Ref:
                return _Ref(doc_id)

        class _Client:
            def collection(self, _name: str) -> _Col:
                return _Col()

        store = FirestoreTTLStore("oauth_states", client=_Client())
        await store.aset("k1", {"u": "alice"}, ttl_s=60)
        assert await store.aget("k1") == {"u": "alice"}
        assert await store.apop("k1") == {"u": "alice"}
        assert await store.apop("k1") is None

    def test_pairing_state_fernet_uses_hkdf_domain_separation_from_token_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        raw_token_key = Fernet.generate_key().decode("ascii")
        monkeypatch.delenv("BG_OAUTH_STATE_SECRET", raising=False)
        monkeypatch.setattr(
            pairing,
            "get_settings",
            lambda: Settings(environment="prod", token_encryption_key=raw_token_key),
        )
        state_fernet = pairing._get_state_fernet()
        assert state_fernet is not None
        token = state_fernet.encrypt(b'{"p":"spotify"}')
        # The raw token_encryption_key cipher must NOT decrypt the HKDF-derived state token.
        with pytest.raises(Exception):
            Fernet(raw_token_key.encode("ascii")).decrypt(token)

    def test_firestore_rules_forges_create_enforces_field_allowlist(self) -> None:
        rules = (REPO_ROOT / "firebase_cfg/firestore.rules").read_text(encoding="utf-8")
        assert "request.resource.data.keys().hasOnly(" in rules


class TestPublicOssSecurityPosture:
    def test_no_private_repo_gcp_ids_or_personal_emails_in_oss_tree(self) -> None:
        import hashlib
        import re

        # Compare lowercase tokens/substrings via SHA-256 digests so this public
        # regression test never embeds private identifiers, project IDs, or PII.
        forbidden_digests = {
            "aa877e0d0352408b13bc4fcb32706c4f4fcb7e889ccedcd3085b08a81aecb1c7",
            "87708fe7e1cb603f6332241c773b763ed0deb079d5fddb425b2d96dae098786a",
            "7cd7090a111aaca0ab7ecf89c5432ba4f525535ab46620377664b9ae34c0a817",
            "04164d46b77cbf8be3d7b4b4c0c4023693843bfe3af823a5529072cdf2b5742e",
            "7e048d72593374471741f04929146cb70117f9619dc13aff4ef4dfd1a816efa8",
            "cf8e76c9ce08e8b5d1f5167b7653b6b24fd9cce0f2babca6b4bb28ca30f6d0d8",
            "ace67aa1c388a7b9114aedb523e96380cb9845328fa90e519193d03ad1accfd6",
            "32a5e385586a5a0034d8b37c1313a4ccc59fb83cd2de311a5cdecd94d09f043c",
            "e2ab443797babcac8d513ee59251d73ba052df9e726b75246760baafbeee4539",
            "c1a55d250771126ef5995c77d3d1920078be5052ebd843a24a70281c5d19638e",
            "ddfa5a04ba1c9cd96a86f345e3bb91f77f13f30a5aa1eae9af783d377750919f",
            "d270d4fbd886f6a28f348f17bba26cfb6864c6890d101868bf3a43bbfecfeff9",
            "aa12dc4c57a20aed6f2b14866fc9fb964e30657042c5ed95b3b7cea409a90e77",
        }
        token_re = re.compile(r"[A-Za-z0-9._%+-]+(?:@[A-Za-z0-9.-]+)?")
        email_domain_re = re.compile(r"@[A-Za-z0-9.-]+\.(?:com|be)\b", re.IGNORECASE)
        allowed_public_emails = {"security@netdev.be"}
        allowed_example_domains = ("@example.com", "@example.net", "@example.org", "@dev.invalid", "@users.noreply.github.com")

        roots = ("backend", "web/src", "deploy", "docs", ".github")
        files: list[Path] = [REPO_ROOT / "AGENTS.md"]
        for rel in roots:
            base = REPO_ROOT / rel
            if base.is_dir():
                files.extend(p for p in base.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
        for fp in files:
            text = fp.read_text(encoding="utf-8", errors="ignore")
            for tok in token_re.findall(text):
                digest = hashlib.sha256(tok.lower().encode("utf-8")).hexdigest()
                assert digest not in forbidden_digests, (
                    f"Forbidden private/PII token (sha256={digest[:12]}) in {fp.relative_to(REPO_ROOT)}"
                )
            for match in re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text):
                low = match.lower()
                if low in allowed_public_emails or low.endswith(allowed_example_domains):
                    continue
                if email_domain_re.search(low) and ("google.com" in low or "altostrat.com" in low or "gmail.com" in low):
                    raise AssertionError(f"Non-public email address found in {fp.relative_to(REPO_ROOT)}")

    def test_github_workflows_pin_shas_persist_creds_false_and_scope_oidc(self) -> None:
        import re

        wf_dir = REPO_ROOT / ".github/workflows"
        for wf in sorted(wf_dir.glob("*.yml")):
            text = wf.read_text(encoding="utf-8")
            uses_refs = re.findall(r"uses:\s*([^\s#]+)", text)
            assert uses_refs, f"Expected uses: entries in {wf.name}"
            for ref in uses_refs:
                assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", ref), f"Unpinned action {ref!r} in {wf.name}"
            checkout_count = len(re.findall(r"uses:\s*actions/checkout@[0-9a-f]{40}", text))
            persist_count = len(re.findall(r"persist-credentials:\s*false", text))
            assert persist_count >= checkout_count, f"Missing persist-credentials: false in {wf.name}"

        deploy_text = (wf_dir / "deploy.yml").read_text(encoding="utf-8")
        top_code = "\n".join(
            ln for ln in deploy_text.split("\nenv:\n", 1)[0].splitlines() if not ln.lstrip().startswith("#")
        )
        assert "id-token: write" not in top_code

    @pytest.mark.asyncio
    async def test_verify_bearer_token_rejects_unverified_email_and_redacts_403(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            auth_mod,
            "_verify_with_admin_sdk",
            AsyncMock(
                return_value={
                    "sub": "u-unverified",
                    "email": "attacker@example.net",
                    "email_verified": False,
                }
            ),
        )
        prod_settings = Settings(
            environment="prod",
            firebase_project_id="barogroove-test",
            allowed_iam_users="owner@example.net",
        )
        with pytest.raises(auth_mod.AuthError) as exc_info:
            await auth_mod.verify_bearer_token("valid.jwt.token", settings=prod_settings)
        assert exc_info.value.status_code == 403
        assert "attacker@example.net" not in str(exc_info.value)

        monkeypatch.setattr(
            auth_mod,
            "_verify_with_admin_sdk",
            AsyncMock(
                return_value={
                    "sub": "u-other",
                    "email": "stranger@example.net",
                    "email_verified": True,
                }
            ),
        )
        with pytest.raises(auth_mod.AuthError) as exc_info2:
            await auth_mod.verify_bearer_token("valid.jwt.token", settings=prod_settings)
        assert exc_info2.value.status_code == 403
        assert "stranger@example.net" not in str(exc_info2.value)
