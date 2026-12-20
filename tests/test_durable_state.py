"""Offline unit & regression tests for BG-W6B Durable Multi-Instance TTL State & Share Rate Limiting.

Covers:
  * MemoryTTLStore: DurableTTLStore protocol, monotonic TTL expiry, LRU eviction,
    single-use pop(), list_values(), and thread safety
  * FirestoreTTLStore: cross-instance round-trip via fake Firestore backend,
    native UTC ``expire_at`` TTL field, expiry cleanup, and graceful fallback
    when local or when Firestore errors
  * Pairing OAuth ``_StateStore`` cross-instance persistence & single-use replay protection
  * ``ForgeJobRegistry`` cross-instance polling, listing, active dedup, and tenancy
  * ``mcp.confirm`` cross-instance ticket issuance, single-use redemption, and replay rejection
  * ``/share/{id}`` and ``/share/{id}/postcard.svg`` per-IP token-bucket 429 + Retry-After
    rate limiting without leaking private playlist existence
"""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.container import get_container
from backend.app.contracts import (
    Coordinates,
    ForgeRequest,
    Playlist,
    Rationale,
    ScoredTrack,
    SkyVector,
    SonicVector,
    Track,
)
from backend.app.forge.jobs import ForgeJobRegistry
from backend.app.main import create_app
from backend.app.mcp import confirm
from backend.app.middleware.rate_limit import TokenBucketLimiter
from backend.app.routes import pairing
from backend.app.routes.share import reset_share_rate_limiter, set_share_rate_limiter
from backend.app.security.durable_store import (
    DurableTTLStore,
    FirestoreTTLStore,
    MemoryTTLStore,
    build_ttl_store,
)

# ---------------------------------------------------------------------------
# Fake Firestore backend (shared across simulated Cloud Run replicas)
# ---------------------------------------------------------------------------


class _FakeSnapshot:
    def __init__(self, doc_id: str, data: dict[str, Any] | None) -> None:
        self.id = doc_id
        self._data = dict(data) if data is not None else None
        self.exists = data is not None

    def to_dict(self) -> dict[str, Any] | None:
        return dict(self._data) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, backing: dict[str, dict[str, Any]], doc_id: str) -> None:
        self._backing = backing
        self._doc_id = doc_id

    def get(self) -> _FakeSnapshot:
        return _FakeSnapshot(self._doc_id, self._backing.get(self._doc_id))

    def set(self, data: dict[str, Any], merge: bool = False) -> None:
        if merge and self._doc_id in self._backing:
            merged = dict(self._backing[self._doc_id])
            merged.update(data)
            self._backing[self._doc_id] = merged
        else:
            self._backing[self._doc_id] = dict(data)

    def delete(self) -> None:
        self._backing.pop(self._doc_id, None)


class _FakeCollection:
    def __init__(self, backing: dict[str, dict[str, Any]]) -> None:
        self._backing = backing

    def document(self, doc_id: str) -> _FakeDocRef:
        return _FakeDocRef(self._backing, doc_id)

    def stream(self) -> list[_FakeSnapshot]:
        return [_FakeSnapshot(doc_id, data) for doc_id, data in list(self._backing.items())]


class _FakeFirestoreClient:
    """In-memory stand-in for ``google.cloud.firestore.Client``."""

    def __init__(self) -> None:
        self.collections: dict[str, dict[str, dict[str, Any]]] = {}

    def collection(self, name: str) -> _FakeCollection:
        bucket = self.collections.setdefault(name, {})
        return _FakeCollection(bucket)


class _FailingFirestoreClient:
    def collection(self, name: str) -> Any:
        raise RuntimeError(f"firestore unavailable for {name}")


# ---------------------------------------------------------------------------
# 1. MemoryTTLStore: TTL expiry, LRU eviction, pop, thread safety
# ---------------------------------------------------------------------------


def test_memory_ttl_store_expiry_and_lru_eviction() -> None:
    now = [100.0]
    store = MemoryTTLStore(max_items=3, default_ttl_s=60.0, clock=lambda: now[0])
    assert isinstance(store, DurableTTLStore)

    store.set("a", {"v": 1})
    store.set("b", {"v": 2})
    store.set("c", {"v": 3})
    assert len(store) == 3

    # Touch "a" so "b" becomes least-recently-used
    assert store.get("a") == {"v": 1}

    # Inserting "d" evicts "b" (LRU), keeping "a", "c", "d"
    store.set("d", {"v": 4})
    assert len(store) == 3
    assert store.get("b") is None
    assert store.get("a") == {"v": 1}
    assert store.get("c") == {"v": 3}
    assert store.get("d") == {"v": 4}

    # Custom shorter TTL expires before default TTL
    store.set("short", {"v": 99}, ttl_s=10.0)
    now[0] += 11.0
    assert store.get("short") is None
    assert store.get("d") == {"v": 4}

    # Single-use pop
    assert store.pop("d") == {"v": 4}
    assert store.pop("d") is None

    # Advance past 60s -> everything remaining expires
    now[0] += 60.0
    assert store.get("c") is None
    assert len(store) == 0


def test_memory_ttl_store_is_thread_safe() -> None:
    store = MemoryTTLStore(max_items=64, default_ttl_s=300.0)
    errors: list[Exception] = []

    def worker(tid: int) -> None:
        try:
            for i in range(50):
                key = f"t{tid}-k{i}"
                store.set(key, {"tid": tid, "i": i})
                _ = store.get(key)
                if i % 3 == 0:
                    store.pop(key)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(idx,)) for idx in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert len(store) <= 64


# ---------------------------------------------------------------------------
# 2. FirestoreTTLStore: cross-instance round-trip, expire_at, fallback
# ---------------------------------------------------------------------------


def test_firestore_ttl_store_cross_instance_round_trip_and_expire_at() -> None:
    fake_fs = _FakeFirestoreClient()
    wall = [1_700_000_000.0]
    mono = [500.0]

    instance_a = FirestoreTTLStore(
        "test_ttl",
        max_items=16,
        default_ttl_s=120.0,
        client=fake_fs,
        wall_clock=lambda: wall[0],
        mono_clock=lambda: mono[0],
    )
    instance_b = FirestoreTTLStore(
        "test_ttl",
        max_items=16,
        default_ttl_s=120.0,
        client=fake_fs,
        wall_clock=lambda: wall[0],
        mono_clock=lambda: mono[0],
    )
    assert isinstance(instance_a, DurableTTLStore)

    instance_a.set("session-1", {"user": "alice", "step": 1}, ttl_s=120.0)

    # Verify native UTC expire_at TTL field is persisted in Firestore document
    docs = fake_fs.collections["test_ttl"]
    assert len(docs) == 1
    stored_doc = next(iter(docs.values()))
    assert isinstance(stored_doc["expire_at"], datetime)
    assert stored_doc["expire_at"].tzinfo == UTC
    assert stored_doc["expire_at"].timestamp() == pytest.approx(wall[0] + 120.0)

    # Instance B reads and lists what Instance A wrote
    assert instance_b.get("session-1") == {"user": "alice", "step": 1}
    listed = instance_b.list_values(limit=10)
    assert listed == [("session-1", {"user": "alice", "step": 1})]

    # Instance B pops it; Instance A can no longer see or pop it
    assert instance_b.pop("session-1") == {"user": "alice", "step": 1}
    assert instance_a.get("session-1") is None
    assert instance_a.pop("session-1") is None

    # TTL expiry across instances
    instance_a.set("ephemeral", {"ok": True}, ttl_s=30.0)
    wall[0] += 31.0
    mono[0] += 31.0
    assert instance_b.get("ephemeral") is None
    assert len(fake_fs.collections["test_ttl"]) == 0


def test_firestore_ttl_store_falls_back_cleanly_when_unavailable_or_local() -> None:
    # Failing Firestore client degrades cleanly to local MemoryTTLStore
    degraded = FirestoreTTLStore(
        "degraded_ns",
        max_items=8,
        default_ttl_s=60.0,
        client=_FailingFirestoreClient(),
    )
    degraded.set("k1", {"val": 42})
    assert degraded.get("k1") == {"val": 42}
    assert degraded.pop("k1") == {"val": 42}
    assert degraded.get("k1") is None

    # Local environment selects MemoryTTLStore via build_ttl_store
    local_store = build_ttl_store("local_ns", max_items=10, default_ttl_s=60.0)
    assert isinstance(local_store, MemoryTTLStore)

    # Injecting a Firestore client selects FirestoreTTLStore
    fs_store = build_ttl_store("remote_ns", firestore_client=_FakeFirestoreClient())
    assert isinstance(fs_store, FirestoreTTLStore)


# ---------------------------------------------------------------------------
# 3. Pairing OAuth _StateStore cross-instance persistence
# ---------------------------------------------------------------------------


def test_pairing_state_store_cross_instance_round_trip_and_single_use() -> None:
    fake_fs = _FakeFirestoreClient()
    store_a = FirestoreTTLStore("oauth_states", client=fake_fs)
    store_b = FirestoreTTLStore("oauth_states", client=fake_fs)

    states_a = pairing._StateStore(store=store_a)
    states_b = pairing._StateStore(store=store_b)

    # Use a raw (non-bg1) state token to prove recovery comes from DurableTTLStore
    raw_state = "raw-oauth-state-token-123"
    pending = pairing._PendingPairing(
        provider="spotify",
        user_id="uid-alice",
        verifier="pkce-verifier-secret",
        return_to="/settings",
        redirect_uri="https://bg.netdev.be/api/pair/spotify/callback",
    )
    states_a.put(raw_state, pending)

    # Instance B sees it via peek() and peek_for_user()
    found = states_b.peek(raw_state)
    assert found is not None
    assert found.user_id == "uid-alice"
    assert found.verifier == "pkce-verifier-secret"

    by_user = states_b.peek_for_user("uid-alice", "spotify")
    assert by_user is not None
    assert by_user[0] == raw_state

    # Instance B consumes it; replay fails on BOTH Instance B and Instance A
    taken = states_b.take(raw_state)
    assert taken is not None
    assert taken.user_id == "uid-alice"
    assert states_b.take(raw_state) is None
    assert states_a.peek(raw_state) is None
    assert states_a.take(raw_state) is None


# ---------------------------------------------------------------------------
# 4. ForgeJobRegistry cross-instance polling, dedup, and tenancy
# ---------------------------------------------------------------------------


def test_forge_job_registry_cross_instance_persistence_and_dedup() -> None:
    async def scenario() -> None:
        fake_fs = _FakeFirestoreClient()
        reg_a = ForgeJobRegistry(store=FirestoreTTLStore("forge_jobs", client=fake_fs))
        reg_b = ForgeJobRegistry(store=FirestoreTTLStore("forge_jobs", client=fake_fs))

        req = ForgeRequest(
            coordinates=Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels"),
            theme_id="petrichor",
            genre_id="any",
            length=6,
            sink="m3u",
            seed=42,
        )

        gate = asyncio.Event()
        runner_calls = 0

        async def runner() -> Any:
            nonlocal runner_calls
            runner_calls += 1
            await gate.wait()
            return SimpleNamespace(playlist=SimpleNamespace(id="pl-cross-1"))

        async def _unexpected_runner() -> Any:
            raise AssertionError("duplicate runner must not execute")

        # Instance A starts job
        job_a, resumed_a = await reg_a.submit(owner="alice", request=req, runner=runner)
        assert resumed_a is False
        await asyncio.sleep(0)  # let job enter running state

        # Instance B observes active job and deduplicates retry without running a second forge
        active_b = reg_b.latest_active("alice")
        assert active_b is not None
        assert active_b.id == job_a.id
        assert active_b.status == "running"

        dedup_job, resumed_b = await reg_b.submit(owner="alice", request=req, runner=_unexpected_runner)
        assert resumed_b is True
        assert dedup_job.id == job_a.id

        # Tenancy: another user cannot hijack or read Alice's job on Instance B
        assert reg_b.get(job_a.id, owner="mallory") is None
        with pytest.raises(PermissionError):
            await reg_b.submit(owner="mallory", request=req, runner=_unexpected_runner, job_id=job_a.id)

        # Complete job on Instance A; Instance B sees done status and playlist_id
        gate.set()
        assert job_a.task is not None
        await job_a.task

        # Wait: SimpleNamespace is not JSON-serializable, so let's also verify dict/pydantic result
        done_b = reg_b.get(job_a.id, owner="alice")
        assert done_b is not None
        assert done_b.status == "done"
        assert runner_calls == 1

        # Second job returning dict payload preserves playlist_id across instances
        async def dict_runner() -> dict[str, Any]:
            return {"playlist": {"id": "pl-durable-99"}}

        req2 = req.model_copy(update={"seed": 99})
        job2, _ = await reg_a.submit(owner="alice", request=req2, runner=dict_runner)
        assert job2.task is not None
        await job2.task

        polled = reg_b.get(job2.id, owner="alice")
        assert polled is not None
        assert polled.status == "done"
        assert polled.envelope().playlist_id == "pl-durable-99"
        listed = reg_b.list_for("alice", limit=5)
        assert {j.id for j in listed} >= {job_a.id, job2.id}

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 5. mcp.confirm cross-instance ticket issuance & single-use redemption
# ---------------------------------------------------------------------------


def test_confirm_tickets_cross_instance_persistence_and_replay_rejection() -> None:
    fake_fs = _FakeFirestoreClient()
    store_a = FirestoreTTLStore("confirm_tickets", client=fake_fs)
    store_b = FirestoreTTLStore("confirm_tickets", client=fake_fs)

    try:
        # Instance A issues ticket
        confirm.set_ticket_store(store_a)
        ticket = confirm.issue("reforge", principal="alice", arguments={"length": 12})
        assert confirm.outstanding() == 1

        # Instance B (fresh local _TICKETS, same Firestore backend) redeems ticket
        confirm.set_ticket_store(store_b)
        assert len(confirm._TICKETS) == 0
        redeemed = confirm.redeem(ticket.token, function="reforge", principal="alice")
        assert redeemed.token == ticket.token
        assert redeemed.function == "reforge"
        assert redeemed.principal == "alice"
        assert redeemed.arguments == {"length": 12}

        # Replay on Instance B fails
        with pytest.raises(confirm.ConfirmationInvalid):
            confirm.redeem(ticket.token, function="reforge", principal="alice")

        # Replay on Instance A also fails
        confirm.set_ticket_store(store_a)
        with pytest.raises(confirm.ConfirmationInvalid):
            confirm.redeem(ticket.token, function="reforge", principal="alice")
    finally:
        confirm.set_ticket_store(None)
        confirm.reset_tickets()


# ---------------------------------------------------------------------------
# 6. /share/{id} and /share/{id}/postcard.svg 429 rate limiting
# ---------------------------------------------------------------------------


def _make_playlist(*, playlist_id: str, title: str, public: bool) -> Playlist:
    sky = SkyVector(
        pressure_trend_6h=-0.5,
        pressure_norm_deviation=-0.2,
        golden_hour_proximity=0.4,
        gust_variance=0.3,
        cloud_depth=0.6,
        precip_intensity=0.2,
        coordinates=Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels"),
    )
    sonic = SonicVector(
        valence=0.4,
        energy=0.5,
        tempo=0.5,
        acousticness=0.5,
        density=0.5,
        grit=0.4,
        spatiality=0.6,
    )
    pl = Playlist(
        id=playlist_id,
        title=title,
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
        rationale=Rationale(headline="Storm approaching.", body="Steady tempo."),
        created_at=datetime(2026, 3, 14, 17, 5, tzinfo=UTC),
        user_id="secret-owner-uid",
        coordinates=Coordinates(latitude=50.8503, longitude=4.3517, label="Brussels"),
    )
    object.__setattr__(pl, "public", public)
    return pl


@pytest.mark.asyncio
async def test_share_endpoint_429_rate_limiting_and_no_private_leak() -> None:
    app = create_app(Settings(environment="local", weather_offline=True, public_host="bg.netdev.be"))
    client = TestClient(app)
    almanac = get_container().almanac()
    await almanac.record_forge(_make_playlist(playlist_id="w6-pub", title="Public Storm", public=True))
    await almanac.record_forge(_make_playlist(playlist_id="w6-priv", title="Hidden Diary", public=False))

    set_share_rate_limiter(TokenBucketLimiter(requests_per_minute=60, burst=2))
    try:
        ip1 = {"X-Forwarded-For": "198.51.100.5"}
        ip2 = {"X-Forwarded-For": "198.51.100.6"}

        assert client.get("/share/w6-pub", headers=ip1).status_code == 200
        assert client.get("/share/w6-pub/postcard.svg", headers=ip1).status_code == 200

        # Exceeding burst returns 429 + Retry-After for public, private, and missing IDs alike
        for path in ("/share/w6-pub", "/share/w6-priv", "/share/does-not-exist"):
            resp = client.get(path, headers=ip1)
            assert resp.status_code == 429
            assert int(resp.headers["retry-after"]) >= 1
            assert resp.headers["cache-control"] == "no-store"
            assert "Hidden Diary" not in resp.text
            assert "secret-owner-uid" not in resp.text

        # Second IP is unaffected
        assert client.get("/share/w6-pub", headers=ip2).status_code == 200
        assert client.get("/share/w6-priv", headers=ip2).status_code == 404
    finally:
        set_share_rate_limiter(None)
        reset_share_rate_limiter()
