"""Regression tests for proxy-controlled client identity.

A caller must never be able to choose its own rate-limit/block identity by
setting X-Forwarded-For. The header is consulted only when the socket peer is an
explicitly trusted proxy, and then the right-most untrusted hop wins.
"""
import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from app.core.client_identity import client_identity
from app.core.config import Settings, settings
from app.middleware.rate_limit import RateLimitMiddleware
from app.services.cache_service import cache_service


class _FakePipeline:
    def __init__(self, store):
        self._store = store
        self._ops = []

    def incr(self, key, amount=1):
        self._ops.append(("incr", key, amount))
        return self

    def expire(self, key, ttl):
        self._ops.append(("expire", key, ttl))
        return self

    async def execute(self):
        results = []
        for op, key, amount in self._ops:
            if op == "incr":
                self._store[key] = self._store.get(key, 0) + amount
                results.append(self._store[key])
            else:
                results.append(True)
        return results


class _FakeRedis:
    def __init__(self):
        self.store = {}

    def pipeline(self):
        return _FakePipeline(self.store)


def _request(peer="testclient", headers=None) -> Request:
    raw = [
        (name.lower().encode(), value.encode())
        for name, value in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/ping",
        "query_string": b"",
        "headers": raw,
        "client": (peer, 51234) if peer else None,
        "server": ("test", 80),
        "scheme": "http",
    }
    return Request(scope)


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_TRUST_FORWARDED", False)
    monkeypatch.setattr(settings, "RATE_LIMIT_TRUSTED_PROXIES", [])


class TestIdentityRules:
    def test_flag_off_ignores_forwarded_header(self, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUST_FORWARDED", False)
        request = _request("10.0.0.9", {"x-forwarded-for": "198.51.100.7"})
        assert client_identity(request) == "10.0.0.9"

    def test_flag_on_without_trusted_peer_ignores_header(self, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUST_FORWARDED", True)
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUSTED_PROXIES", ["10.0.0.1"])
        request = _request("10.0.0.9", {"x-forwarded-for": "198.51.100.7"})
        assert client_identity(request) == "10.0.0.9"

    def test_trusted_peer_honours_forwarded_client(self, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUST_FORWARDED", True)
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUSTED_PROXIES", ["10.0.0.1"])
        request = _request("10.0.0.1", {"x-forwarded-for": "198.51.100.7"})
        assert client_identity(request) == "198.51.100.7"

    def test_cidr_trusted_peer(self, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUST_FORWARDED", True)
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUSTED_PROXIES", ["10.0.0.0/8"])
        request = _request("10.1.2.3", {"x-forwarded-for": "198.51.100.7"})
        assert client_identity(request) == "198.51.100.7"

    def test_rightmost_untrusted_hop_wins(self, monkeypatch):
        """A proxy that appends must not leave an attacker's left-most value in charge."""
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUST_FORWARDED", True)
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUSTED_PROXIES", ["10.0.0.1", "10.0.0.2"])
        request = _request(
            "10.0.0.2",
            {"x-forwarded-for": "198.51.100.200, 198.51.100.7, 10.0.0.1"},
        )
        assert client_identity(request) == "198.51.100.7"

    def test_malformed_forwarded_values_are_skipped(self, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUST_FORWARDED", True)
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUSTED_PROXIES", ["10.0.0.1"])
        request = _request(
            "10.0.0.1",
            {"x-forwarded-for": "not-an-ip, 198.51.100.7", "x-real-ip": "203.0.113.4"},
        )
        assert client_identity(request) == "198.51.100.7"
        request = _request("10.0.0.1", {"x-forwarded-for": "not-an-ip", "x-real-ip": "203.0.113.4"})
        assert client_identity(request) == "203.0.113.4"

    def test_no_client_falls_back_to_unknown(self):
        assert client_identity(_request(None)) == "unknown"


class TestConfigParsing:
    def test_comma_separated_env_value(self):
        parsed = Settings(RATE_LIMIT_TRUSTED_PROXIES="10.0.0.1, 10.0.0.0/8")
        assert parsed.RATE_LIMIT_TRUSTED_PROXIES == ["10.0.0.1", "10.0.0.0/8"]

    def test_json_array_env_value(self):
        parsed = Settings(RATE_LIMIT_TRUSTED_PROXIES='["10.0.0.1", "10.0.0.2"]')
        assert parsed.RATE_LIMIT_TRUSTED_PROXIES == ["10.0.0.1", "10.0.0.2"]


def _rate_app():
    async def ok(request):
        return PlainTextResponse("ok")

    app = Starlette(routes=[Route("/ping", ok)])
    app.add_middleware(RateLimitMiddleware)
    return app


@pytest.mark.asyncio
async def test_spoofed_forwarded_header_cannot_bypass_limit(monkeypatch):
    fake = _FakeRedis()

    async def _get_client():
        return fake

    monkeypatch.setattr(cache_service, "_get_client", _get_client)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_DEFAULT", "1/minute")
    monkeypatch.setattr(settings, "RATE_LIMIT_TRUST_FORWARDED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_TRUSTED_PROXIES", ["10.0.0.1"])

    # Socket peer is NOT the trusted proxy: both identities collapse to the
    # real peer bucket, so the second request is throttled.
    transport = httpx.ASGITransport(app=_rate_app(), client=("10.0.0.9", 5000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        auth = {"Authorization": "Bearer token"}
        assert (await client.get("/ping", headers={**auth, "x-forwarded-for": "198.51.100.7"})).status_code == 200
        blocked = await client.get("/ping", headers={**auth, "x-forwarded-for": "203.0.113.9"})
        assert blocked.status_code == 429


@pytest.mark.asyncio
async def test_trusted_proxy_forwarded_identities_are_separate(monkeypatch):
    fake = _FakeRedis()

    async def _get_client():
        return fake

    monkeypatch.setattr(cache_service, "_get_client", _get_client)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_DEFAULT", "1/minute")
    monkeypatch.setattr(settings, "RATE_LIMIT_TRUST_FORWARDED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_TRUSTED_PROXIES", ["10.0.0.1"])

    transport = httpx.ASGITransport(app=_rate_app(), client=("10.0.0.1", 5000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        auth = {"Authorization": "Bearer token"}
        assert (await client.get("/ping", headers={**auth, "x-forwarded-for": "198.51.100.7"})).status_code == 200
        assert (await client.get("/ping", headers={**auth, "x-forwarded-for": "203.0.113.9"})).status_code == 200
