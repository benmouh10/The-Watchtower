"""Hermetic tests for the Threat Lens scoring worker task."""
import weakref

import pytest
from celery.signals import worker_ready

from app.core.config import settings
from app.worker import celery_app as celery_mod  # registers the worker_ready hook
from app.services import threat_lens as tl
from app.worker import threat_tasks
from app.worker.threat_tasks import analyze_telemetry_task
from shared_core.model import AnomalyDetector
from shared_core.training import build_synthetic_traffic

from tests._threat_fakes import threat_cache  # noqa: F401 (fixture re-export)

ATTACK = {
    "ip": "203.0.113.66",
    "method": "POST",
    "path": "/api/auth/login",
    "payload_bytes": 400_000,
    "header_count": 5,
    "header_entropy": 1.4,
    "user_agent_present": False,
    "user_agent_length": 0,
    "content_type_is_json": True,
    "has_authorization": False,
    "has_forwarded": False,
    "path_depth": 3,
    "is_api_path": True,
    "time_of_day": 0.5,
    "endpoint_sensitivity": 1.0,
    "status": 401,
    "request_rate": 0.0,
}

NORMAL = {
    "ip": "198.51.100.7",
    "method": "GET",
    "path": "/api/articles/42",
    "payload_bytes": 0,
    "header_count": 12,
    "header_entropy": 4.8,
    "user_agent_present": True,
    "user_agent_length": 110,
    "content_type_is_json": False,
    "has_authorization": True,
    "has_forwarded": False,
    "path_depth": 3,
    "is_api_path": True,
    "time_of_day": 0.6,
    "endpoint_sensitivity": 0.5,
    "status": 200,
    "request_rate": 0.0,
}


@pytest.fixture
def trained_model(tmp_path, monkeypatch):
    """Train a small model and point the worker at it; reset the module cache."""
    normal, _ = build_synthetic_traffic(n_normal=150, n_attack=75, seed=7)
    path = tmp_path / "threat_lens.joblib"
    AnomalyDetector(str(path), seed=7).train(normal).persist()
    monkeypatch.setattr(settings, "THREAT_LENS_MODEL_PATH", str(path))
    monkeypatch.setattr(threat_tasks, "_detector", None)
    return path


@pytest.fixture
def noop_side_effects(monkeypatch):
    """Keep a block decision from touching Redis-blocked markers or the DB."""
    block_calls = []

    async def _block(identity, reason):
        block_calls.append((identity, reason))

    async def _persist(identity, reason, risk, source="THREAT_LENS"):
        pass

    monkeypatch.setattr(tl, "block_identity", _block)
    monkeypatch.setattr(tl, "persist_block", _persist)
    return block_calls


class TestScoring:
    def test_attack_flow_blocks_after_min_anomalies(self, threat_cache, trained_model, noop_side_effects):
        outcomes = [analyze_telemetry_task(dict(ATTACK)) for _ in range(5)]
        assert outcomes[0]["anomalous"] is True
        assert outcomes[0].get("blocked") is None
        assert all(o.get("blocked") is True for o in outcomes[1:])
        assert [o["identity"] for o in outcomes[1:]] == [ATTACK["ip"]] * 4

    def test_normal_flow_never_blocks(self, threat_cache, trained_model, noop_side_effects):
        outcomes = [analyze_telemetry_task(dict(NORMAL)) for _ in range(5)]
        assert len(outcomes) == 5
        assert all(o.get("blocked") is None for o in outcomes)

    def test_block_decision_records_blocked_identity(self, threat_cache, trained_model, noop_side_effects):
        block_calls = noop_side_effects
        for _ in range(2):
            analyze_telemetry_task(dict(ATTACK))
        assert block_calls and block_calls[0][0] == ATTACK["ip"]

    def test_window_is_per_identity(self, threat_cache, trained_model, noop_side_effects):
        for _ in range(3):
            analyze_telemetry_task(dict(ATTACK))
        for _ in range(5):
            assert analyze_telemetry_task(dict(NORMAL)).get("blocked") is None


class TestFailOpen:
    def test_missing_model_skips_without_raising(self, threat_cache, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "THREAT_LENS_MODEL_PATH", str(tmp_path / "missing.joblib"))
        monkeypatch.setattr(threat_tasks, "_detector", None)
        result = analyze_telemetry_task(dict(ATTACK))
        assert result["skipped"] is True
        assert result["reason"] == "model_unavailable"

    def test_model_appearing_later_self_heals(self, threat_cache, tmp_path, monkeypatch, noop_side_effects):
        """The cached detector retries the load instead of locking 'unloaded' in."""
        monkeypatch.setattr(threat_tasks, "_detector", None)
        normal, _ = build_synthetic_traffic(n_normal=150, n_attack=75, seed=7)
        path = tmp_path / "threat_lens.joblib"
        monkeypatch.setattr(settings, "THREAT_LENS_MODEL_PATH", str(path))

        assert analyze_telemetry_task(dict(ATTACK))["reason"] == "model_unavailable"

        AnomalyDetector(str(path), seed=7).train(normal).persist()
        outcome = analyze_telemetry_task(dict(ATTACK))
        assert outcome.get("skipped") is not True
        assert outcome["anomalous"] is True

    def test_unknown_identity_is_skipped(self, threat_cache, trained_model, noop_side_effects):
        payload = dict(ATTACK)
        payload["ip"] = "unknown"
        result = analyze_telemetry_task(payload)
        assert result["skipped"] is True
        assert result["reason"] == "no_identity"

    def test_empty_payload_is_handled(self, threat_cache, trained_model, noop_side_effects):
        result = analyze_telemetry_task({})
        assert result["identity"] == "unknown"
        assert result["skipped"] is True

    def test_redis_down_drops_event_quietly(self, monkeypatch, trained_model, noop_side_effects):
        async def _boom():
            raise RuntimeError("redis down")

        from app.services.cache_service import cache_service

        monkeypatch.setattr(cache_service, "_get_client", _boom)
        result = analyze_telemetry_task(dict(ATTACK))
        assert result["skipped"] is True
        assert result["reason"] == "scoring_error"


class TestIdentityPolicy:
    @pytest.mark.parametrize(
        "identity,expected",
        [
            ("127.0.0.1", True),
            ("::1", True),
            ("172.16.1.1", True),
            ("10.2.3.4", True),
            ("192.168.1.1", True),
            ("203.0.113.66", False),  # TEST-NET-3: blockable for demos
            ("198.51.100.55", False),  # TEST-NET-2: blockable for demos
            ("not-an-ip", False),
        ],
    )
    def test_is_private_identity(self, identity, expected):
        assert tl.is_private_identity(identity) is expected

    def test_private_peer_never_locked_out(self, threat_cache, trained_model, monkeypatch):
        """A private/dev peer is watched (feed entry) but never marked or audited."""
        persisted = []

        async def _persist(*args, **kwargs):
            persisted.append(args)

        monkeypatch.setattr(tl, "persist_block", _persist)
        payload = dict(ATTACK)
        payload["ip"] = "10.0.0.5"
        outcomes = [analyze_telemetry_task(dict(payload)) for _ in range(3)]

        assert all(o["anomalous"] for o in outcomes)
        assert outcomes[-1]["blocked"] is False
        assert outcomes[-1]["note"] == "private_peer_skipped"
        assert f"{settings.THREAT_LENS_BLOCKLIST_KEY_PREFIX}:10.0.0.5" not in threat_cache.store
        assert threat_cache.store.get(settings.THREAT_LENS_BLOCKS_FEED_KEY), "feed records the decision"
        assert persisted == []

    def test_non_private_peer_still_blocked(self, threat_cache, trained_model, noop_side_effects):
        outcomes = [analyze_telemetry_task(dict(ATTACK)) for _ in range(3)]
        assert outcomes[2]["blocked"] is True


class TestPersistBlock:
    """The REAL persist_block against a faked session factory.

    The admin route tests monkeypatch persist_block entirely, so this class is
    the only guard that the function actually executes a block-row upsert and
    commits it. A NameError/import slip inside the function would surface here
    as 'execute never called' (the function fails before reaching the session).
    """

    class _FakeSession:
        def __init__(self):
            self.executed = []
            self.commits = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def execute(self, stmt):
            self.executed.append(stmt)

        async def commit(self):
            self.commits += 1

    @pytest.mark.asyncio
    async def test_persist_block_executes_upsert_and_commits(self, monkeypatch):
        from app.core import database as dbmod

        session = TestPersistBlock._FakeSession()

        def _factory():
            return session

        monkeypatch.setattr(dbmod, "AsyncSessionFactory", _factory)
        await tl.persist_block("203.0.113.200", "manual_block_by_admin", 1.0, "MANUAL")
        assert len(session.executed) == 1
        assert session.commits == 1
        assert "INSERT INTO blocked_ips" in str(session.executed[0])


class TestStartupWarm:
    """The artifact is deserialized at worker boot, not on the first request."""

    @staticmethod
    def _receiver_functions(signal):
        functions = []
        for _, receiver in signal.receivers:
            target = receiver() if isinstance(receiver, weakref.ReferenceType) else receiver
            if target is not None:
                functions.append(target)
        return functions

    def test_handler_is_connected_to_worker_ready(self):
        assert celery_mod._warm_threat_lens_detector in self._receiver_functions(worker_ready)

    def test_startup_loads_model_without_a_telemetry_event(self, trained_model):
        # trained_model resets threat_tasks._detector to None, mirroring a fresh
        # process. No analyze_telemetry_task call happens before the warm hook.
        assert threat_tasks._detector is None

        celery_mod._warm_threat_lens_detector()

        assert threat_tasks._detector is not None
        assert threat_tasks._detector.is_loaded is True

    def test_startup_missing_model_does_not_crash_the_worker(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "THREAT_LENS_MODEL_PATH", str(tmp_path / "missing.joblib"))
        monkeypatch.setattr(threat_tasks, "_detector", None)

        # Fail-open: the signal handler swallows the load error so a missing or
        # late-mounted artifact never prevents the worker from starting.
        celery_mod._warm_threat_lens_detector()

        assert threat_tasks._detector is not None
        assert threat_tasks._detector.is_loaded is False