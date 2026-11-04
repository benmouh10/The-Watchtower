"""Hermetic tests for the Threat Lens operator whitelist."""
import httpx
import pytest

from app.core.config import settings
from app.services import threat_lens as tl
from app.worker import threat_tasks
from app.worker.threat_tasks import analyze_telemetry_task
from shared_core.model import AnomalyDetector
from shared_core.training import build_synthetic_traffic

from tests._threat_fakes import threat_admin_api, threat_cache  # noqa: F401

_PREFIX = "/api/v1/admin"

ATTACK = {
    "ip": "203.0.113.77",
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


@pytest.fixture
def trained_model(tmp_path, monkeypatch):
    normal, _ = build_synthetic_traffic(n_normal=150, n_attack=75, seed=7)
    path = tmp_path / "threat_lens.joblib"
    AnomalyDetector(str(path), seed=7).train(normal).persist()
    monkeypatch.setattr(settings, "THREAT_LENS_MODEL_PATH", str(path))
    monkeypatch.setattr(threat_tasks, "_detector", None)
    return path


class TestWhitelistService:
    @pytest.mark.asyncio
    async def test_add_list_and_remove(self, threat_cache):
        entry = await tl.add_whitelist("203.0.113.70", note="partner office")
        assert entry["ip"] == "203.0.113.70"
        assert entry["note"] == "partner office"
        assert await tl.is_whitelisted("203.0.113.70") is True
        assert await tl.is_whitelisted("203.0.113.71") is False

        listed = await tl.list_whitelist()
        assert [e["ip"] for e in listed] == ["203.0.113.70"]

        assert await tl.remove_whitelist("203.0.113.70") is True
        assert await tl.is_whitelisted("203.0.113.70") is False
        assert await tl.remove_whitelist("203.0.113.70") is False

    @pytest.mark.asyncio
    async def test_list_is_newest_first(self, threat_cache):
        await tl.add_whitelist("203.0.113.72")
        await tl.add_whitelist("203.0.113.73")
        # Force distinct timestamps without sleeping.
        threat_cache.hashes[settings.THREAT_LENS_WHITELIST_KEY]["203.0.113.72"] = (
            '{"ip": "203.0.113.72", "added_at": 1, "note": ""}'
        )
        listed = await tl.list_whitelist()
        assert [e["ip"] for e in listed] == ["203.0.113.73", "203.0.113.72"]

    @pytest.mark.asyncio
    async def test_whitelist_bypasses_an_existing_marker(self, threat_cache):
        marker = f"{settings.THREAT_LENS_BLOCKLIST_KEY_PREFIX}:203.0.113.74"
        threat_cache.store[marker] = "1"
        assert await tl.is_identity_blocked("203.0.113.74") is True

        await tl.add_whitelist("203.0.113.74")
        assert await tl.is_identity_blocked("203.0.113.74") is False

    @pytest.mark.asyncio
    async def test_block_identity_never_writes_a_marker_when_whitelisted(self, threat_cache):
        await tl.add_whitelist("203.0.113.75")
        await tl.block_identity("203.0.113.75", "anomalous_x2_risk_0.99")

        marker = f"{settings.THREAT_LENS_BLOCKLIST_KEY_PREFIX}:203.0.113.75"
        assert marker not in threat_cache.store
        feed = await tl.recent_blocks(5)
        assert feed[0]["enforced"] is False
        assert feed[0]["whitelisted"] is True
        assert feed[0]["reason"].startswith("whitelisted:")

    @pytest.mark.asyncio
    async def test_list_is_fail_open_when_redis_is_down(self, monkeypatch):
        from app.services.cache_service import cache_service

        async def _boom():
            raise RuntimeError("redis down")

        monkeypatch.setattr(cache_service, "_get_client", _boom)
        assert await tl.list_whitelist() == []
        assert await tl.is_whitelisted("203.0.113.76") is False


class TestWorkerRespectsWhitelist:
    def test_whitelisted_identity_is_never_enforced(self, threat_cache, trained_model):
        threat_cache.hashes[settings.THREAT_LENS_WHITELIST_KEY] = {
            ATTACK["ip"]: '{"ip": "%s", "added_at": 1, "note": ""}' % ATTACK["ip"]
        }
        outcomes = [analyze_telemetry_task(dict(ATTACK)) for _ in range(3)]

        assert outcomes[-1]["anomalous"] is True
        assert outcomes[-1]["blocked"] is False
        assert outcomes[-1]["note"] == "whitelisted_skipped"
        marker = f"{settings.THREAT_LENS_BLOCKLIST_KEY_PREFIX}:{ATTACK['ip']}"
        assert marker not in threat_cache.store

    def test_removing_from_whitelist_restores_enforcement(
        self, threat_cache, trained_model
    ):
        threat_cache.hashes[settings.THREAT_LENS_WHITELIST_KEY] = {
            ATTACK["ip"]: '{"ip": "%s", "added_at": 1, "note": ""}' % ATTACK["ip"]
        }
        analyze_telemetry_task(dict(ATTACK))
        del threat_cache.hashes[settings.THREAT_LENS_WHITELIST_KEY][ATTACK["ip"]]
        # The scoring window survived, so the very next event still blocks.
        outcome = analyze_telemetry_task(dict(ATTACK))
        assert outcome["blocked"] is True
        marker = f"{settings.THREAT_LENS_BLOCKLIST_KEY_PREFIX}:{ATTACK['ip']}"
        assert threat_cache.store[marker] == "1"


class TestWhitelistEndpoints:
    @pytest.mark.asyncio
    async def test_post_adds_and_lifts_an_active_block(self, threat_admin_api, threat_cache):
        app, _rows = threat_admin_api
        identity = "203.0.113.80"
        threat_cache.store[f"{settings.THREAT_LENS_BLOCKLIST_KEY_PREFIX}:{identity}"] = "1"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                f"{_PREFIX}/threat/whitelist", json={"ip": identity, "note": "trusted"}
            )

        assert response.status_code == 201
        body = response.json()
        assert body["ip"] == identity
        assert body["cleared_enforcement"] is True
        assert await tl.is_whitelisted(identity) is True
        assert f"{settings.THREAT_LENS_BLOCKLIST_KEY_PREFIX}:{identity}" not in threat_cache.store

    @pytest.mark.asyncio
    async def test_post_rejects_bogus_ip(self, threat_admin_api):
        app, _rows = threat_admin_api
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                f"{_PREFIX}/threat/whitelist", json={"ip": "not-an-ip"}
            )
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_post_reports_cache_outage_as_503(self, threat_admin_api, monkeypatch):
        app, _rows = threat_admin_api

        async def _boom(identity, note=None):
            raise RuntimeError("redis down")

        monkeypatch.setattr(tl, "add_whitelist", _boom)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                f"{_PREFIX}/threat/whitelist", json={"ip": "203.0.113.81"}
            )
        assert response.status_code == 503

    @pytest.mark.asyncio
    async def test_get_lists_entries(self, threat_admin_api):
        app, _rows = threat_admin_api
        await tl.add_whitelist("203.0.113.82", note="ops")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            body = (await client.get(f"{_PREFIX}/threat/whitelist")).json()
        assert body["count"] == 1
        assert body["whitelist"][0]["ip"] == "203.0.113.82"
        assert body["whitelist"][0]["note"] == "ops"

    @pytest.mark.asyncio
    async def test_delete_removes_entry(self, threat_admin_api):
        app, _rows = threat_admin_api
        await tl.add_whitelist("203.0.113.83")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.delete(f"{_PREFIX}/threat/whitelist/203.0.113.83")
        assert response.status_code == 200
        assert response.json()["removed"] is True
        assert await tl.is_whitelisted("203.0.113.83") is False

    @pytest.mark.asyncio
    async def test_delete_missing_is_404(self, threat_admin_api):
        app, _rows = threat_admin_api
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.delete(f"{_PREFIX}/threat/whitelist/203.0.113.84")
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_rejects_bogus_ip(self, threat_admin_api):
        app, _rows = threat_admin_api
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.delete(f"{_PREFIX}/threat/whitelist/999.1.1.1")
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_manual_block_refuses_a_whitelisted_identity(self, threat_admin_api):
        app, _rows = threat_admin_api
        await tl.add_whitelist("203.0.113.85")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                f"{_PREFIX}/threat/blocks", json={"ip": "203.0.113.85"}
            )
        assert response.status_code == 409

    @pytest.mark.asyncio
    async def test_blocks_listing_flags_whitelisted_rows(self, threat_admin_api):
        app, rows = threat_admin_api
        from datetime import datetime, timezone
        from types import SimpleNamespace

        now = datetime.now(timezone.utc)
        rows.append(
            SimpleNamespace(
                ip="203.0.113.86",
                source="THREAT_LENS",
                reason="anomalous_x2_risk_0.99",
                risk_score=0.99,
                blocked_at=now,
                expires_at=now,
            )
        )
        await tl.add_whitelist("203.0.113.86")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            body = (await client.get(f"{_PREFIX}/threat/blocks")).json()
        assert body["blocks"][0]["whitelisted"] is True
        assert body["blocks"][0]["active"] is False
