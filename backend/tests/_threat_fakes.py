"""Shared in-memory Redis fake for Threat Lens hermetic tests.

Same philosophy as ``tests/test_rate_limit.py``'s own fake: enough surface to
exercise the code under test (get/set/delete, INCR for the rate window, the
RPUSH/LTRIM/LRANGE trio for the anomaly window and the score buffer, and the
hash commands backing the whitelist) without a live cache.
"""
import pytest

from app.services.cache_service import cache_service


class FakeRedis:
    def __init__(self) -> None:
        self.store: dict = {}
        self.hashes: dict = {}

    async def get(self, key):
        return self.store.get(key)

    async def mget(self, *keys):
        return [self.store.get(key) for key in keys]

    async def set(self, key, value, ex=None):
        self.store[key] = value
        return True

    async def delete(self, *keys):
        deleted = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                deleted += 1
        return deleted

    async def incr(self, key):
        self.store[key] = int(self.store.get(key, 0)) + 1
        return self.store[key]

    async def expire(self, key, ttl):
        self.store.setdefault("_ttl", {})[key] = ttl
        return True

    async def rpush(self, key, value):
        self.store.setdefault(key, []).append(value)
        return len(self.store[key])

    async def lpush(self, key, value):
        self.store.setdefault(key, []).insert(0, value)
        return len(self.store[key])

    async def ltrim(self, key, start, stop):
        values = self.store.get(key, [])
        n = len(values)
        start = max(0, min(n + start if start < 0 else start, n))
        stop = max(0, min(n + stop if stop < 0 else stop, n - 1))
        self.store[key] = values[start : stop + 1] if stop >= start else []
        return True

    async def lrange(self, key, start, stop):
        values = self.store.get(key, [])
        n = len(values)
        start = max(0, min(n + start if start < 0 else start, n))
        stop = max(0, min(n + stop if stop < 0 else stop, n - 1))
        return values[start : stop + 1] if stop >= start else []

    # ── hashes (whitelist) ──────────────────────────────────────────────
    async def hset(self, key, field, value):
        bucket = self.hashes.setdefault(key, {})
        is_new = field not in bucket
        bucket[field] = value
        return 1 if is_new else 0

    async def hexists(self, key, field):
        return field in self.hashes.get(key, {})

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def hdel(self, key, *fields):
        bucket = self.hashes.get(key, {})
        removed = 0
        for field in fields:
            if field in bucket:
                del bucket[field]
                removed += 1
        return removed


@pytest.fixture
def threat_cache(monkeypatch):
    fake = FakeRedis()

    async def _get_client():
        return fake

    monkeypatch.setattr(cache_service, "_get_client", _get_client)
    return fake


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None


class _FakeDb:
    def __init__(self, rows):
        self._rows = rows
        self.closed = False

    async def execute(self, stmt):
        return _FakeResult(self._rows)

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def close(self):
        self.closed = True


@pytest.fixture
def threat_admin_api(threat_cache):
    """Real admin router over a faked ADMIN principal and an in-memory DB.

    Returns ``(app, rows)``: append ``SimpleNamespace`` block rows to ``rows``
    to seed the listing endpoint.
    """
    from types import SimpleNamespace

    from fastapi import FastAPI

    from app.controllers.admin_controller import require_admin, router as admin_router
    from app.core.database import get_db

    app = FastAPI()
    app.include_router(admin_router, prefix="/api/v1/admin")

    async def _fake_admin():
        return SimpleNamespace(id=None, name="admin", role="ADMIN")

    rows = []

    async def _fake_get_db():
        db = _FakeDb(rows)
        try:
            yield db
        finally:
            await db.close()

    app.dependency_overrides[require_admin] = _fake_admin
    app.dependency_overrides[get_db] = _fake_get_db
    return app, rows
