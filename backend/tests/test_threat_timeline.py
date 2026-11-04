"""Hermetic tests for the Threat Lens score timeline (buffer + admin API)."""
import json

import httpx
import pytest

from app.core.config import settings
from app.services import threat_lens as tl

from tests._threat_fakes import threat_admin_api, threat_cache  # noqa: F401

_PREFIX = "/api/v1/admin"


class TestScoreBuffer:
    @pytest.mark.asyncio
    async def test_record_score_appends_newest_first_on_the_wire(self, threat_cache):
        await tl.record_score("203.0.113.20", 0.12, path="/api/v1/events/latest", method="GET")
        await tl.record_score(
            "203.0.113.21", 0.97, path="/api/v1/auth/login", method="POST", blocked=True
        )

        raw = threat_cache.store[settings.THREAT_LENS_SCORES_KEY]
        assert len(raw) == 2
        newest = json.loads(raw[0])
        assert newest["ip"] == "203.0.113.21"
        assert newest["risk"] == 0.97
        assert newest["blocked"] is True
        assert newest["path"] == "/api/v1/auth/login"
        assert isinstance(newest["ts"], int)

    @pytest.mark.asyncio
    async def test_buffer_is_trimmed_to_configured_size(self, threat_cache, monkeypatch):
        monkeypatch.setattr(settings, "THREAT_LENS_SCORES_BUFFER_SIZE", 5)
        for risk in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7):
            await tl.record_score("203.0.113.30", risk)

        raw = threat_cache.store[settings.THREAT_LENS_SCORES_KEY]
        assert len(raw) == 5
        # Newest at the head, so the oldest surviving sample is 0.3.
        assert [json.loads(item)["risk"] for item in raw] == [0.7, 0.6, 0.5, 0.4, 0.3]

    @pytest.mark.asyncio
    async def test_recent_scores_returns_oldest_first(self, threat_cache):
        for risk in (0.11, 0.22, 0.99):
            await tl.record_score("203.0.113.31", risk)
        samples = await tl.recent_scores(10)
        assert [s["risk"] for s in samples] == [0.11, 0.22, 0.99]

    @pytest.mark.asyncio
    async def test_corrupt_sample_is_skipped(self, threat_cache):
        threat_cache.store[settings.THREAT_LENS_SCORES_KEY] = ["not-json", '{"risk": 0.5}']
        samples = await tl.recent_scores(10)
        assert samples == [{"risk": 0.5}]

    @pytest.mark.asyncio
    async def test_record_score_is_fail_open(self, monkeypatch):
        from app.services.cache_service import cache_service

        async def _boom():
            raise RuntimeError("redis down")

        monkeypatch.setattr(cache_service, "_get_client", _boom)
        # Must not raise: losing a chart point is never worth failing a request.
        await tl.record_score("203.0.113.32", 0.5)

    @pytest.mark.asyncio
    async def test_recent_scores_is_fail_open(self, monkeypatch):
        from app.services.cache_service import cache_service

        async def _boom():
            raise RuntimeError("redis down")

        monkeypatch.setattr(cache_service, "_get_client", _boom)
        assert await tl.recent_scores(10) == []


class TestTimelineEndpoint:
    @pytest.mark.asyncio
    async def test_returns_samples_and_live_threshold(self, threat_admin_api):
        app, _rows = threat_admin_api
        await tl.record_score("203.0.113.40", 0.15, path="/api/v1/events/latest", method="GET")
        await tl.record_score("203.0.113.41", 0.99, path="/api/v1/auth/login", method="POST")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(f"{_PREFIX}/threat/timeline?limit=100")

        assert response.status_code == 200
        body = response.json()
        assert body["count"] == 2
        assert body["threshold"] == settings.THREAT_LENS_RISK_THRESHOLD
        assert [s["ip"] for s in body["samples"]] == ["203.0.113.40", "203.0.113.41"]

    @pytest.mark.asyncio
    async def test_empty_buffer_is_a_clean_empty_series(self, threat_admin_api):
        app, _rows = threat_admin_api
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            body = (await client.get(f"{_PREFIX}/threat/timeline")).json()
        assert body["count"] == 0
        assert body["samples"] == []

    @pytest.mark.asyncio
    async def test_limit_is_bounded(self, threat_admin_api):
        app, _rows = threat_admin_api
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            too_small = await client.get(f"{_PREFIX}/threat/timeline?limit=0")
            too_big = await client.get(f"{_PREFIX}/threat/timeline?limit=5000")
        assert too_small.status_code == 422
        assert too_big.status_code == 422


class TestFeedEnforcementFlag:
    @pytest.mark.asyncio
    async def test_enforced_flag_is_recorded_and_parsed(self, threat_cache):
        await tl.block_identity("203.0.113.50", "anomalous_x2_risk_0.97", enforce=True)
        await tl.block_identity("10.0.0.5", "anomalous_x3_risk_0.91", enforce=False)

        feed = await tl.recent_blocks(10)
        by_ip = {entry["ip"]: entry for entry in feed}
        assert by_ip["203.0.113.50"]["enforced"] is True
        assert by_ip["10.0.0.5"]["enforced"] is False
        assert by_ip["203.0.113.50"]["ts"] > 0
        assert by_ip["203.0.113.50"]["ts_iso"].endswith("+00:00")

    @pytest.mark.asyncio
    async def test_legacy_three_field_entries_are_inferred(self, threat_cache):
        threat_cache.store[settings.THREAT_LENS_BLOCKS_FEED_KEY] = [
            "1791373803|203.0.113.60|anomalous_x2_risk_0.99",
            "1791373802|172.18.0.1|anomalous_x4_risk_0.84",
        ]
        feed = {entry["ip"]: entry for entry in await tl.recent_blocks(10)}
        assert feed["203.0.113.60"]["enforced"] is True
        assert feed["172.18.0.1"]["enforced"] is False

    @pytest.mark.asyncio
    async def test_feed_is_trimmed_to_configured_size(self, threat_cache, monkeypatch):
        monkeypatch.setattr(settings, "THREAT_LENS_BLOCKS_FEED_SIZE", 3)
        for last_octet in range(5):
            await tl.block_identity(f"203.0.113.{last_octet}", "anomalous_x2_risk_0.99")

        raw = threat_cache.store[settings.THREAT_LENS_BLOCKS_FEED_KEY]
        assert len(raw) == 3
        # Newest at the head: the last block wins, the first two were trimmed.
        assert "203.0.113.4" in raw[0]
        assert all("203.0.113.0" not in item for item in raw)
