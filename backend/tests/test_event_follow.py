"""Event follow persistence and route policy (Sprint 2 #27).

The service is exercised with a tiny in-memory session double: the contract
under test is that following is idempotent, keyed by (user, event), and refuses
orphan subscriptions. Navigation/auth policy is checked against the real app.
"""
import uuid

import pytest
from fastapi import HTTPException

from app.controllers.auth_controller import get_current_user
from app.entities.models import EventFollow
from app.main import app
from app.services import event_service


class _Result:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class _FakeDB:
    def __init__(self, event_ids=(), rows=None):
        self.event_ids = set(event_ids)
        self.rows = list(rows or [])
        self.commits = 0
        self.deleted = []

    async def scalar(self, statement):
        return next(iter(self.event_ids), None)

    async def execute(self, statement):
        # The tests use a single user/event pair, so the first row is the match.
        return _Result(self.rows[0] if self.rows else None)

    def add(self, row):
        self.rows.append(row)

    async def delete(self, row):
        self.rows.remove(row)
        self.deleted.append(row)

    async def commit(self):
        self.commits += 1


@pytest.mark.asyncio
async def test_follow_persists_one_subscription():
    event_id, user_id = uuid.uuid4(), uuid.uuid4()
    db = _FakeDB(event_ids=[event_id])

    result = await event_service.follow_event(db, event_id, user_id)

    assert result["event_id"] == str(event_id)
    assert result["following"] is True
    assert result["already_following"] is False
    assert db.commits == 1
    assert len(db.rows) == 1
    assert isinstance(db.rows[0], EventFollow)
    assert db.rows[0].user_id == user_id
    assert db.rows[0].event_id == event_id


@pytest.mark.asyncio
async def test_follow_twice_is_idempotent():
    event_id, user_id = uuid.uuid4(), uuid.uuid4()
    existing = EventFollow(user_id=user_id, event_id=event_id)
    db = _FakeDB(event_ids=[event_id], rows=[existing])

    result = await event_service.follow_event(db, event_id, user_id)

    assert result["already_following"] is True
    assert db.rows == [existing]
    assert db.commits == 0


@pytest.mark.asyncio
async def test_follow_missing_event_is_404():
    db = _FakeDB()
    with pytest.raises(HTTPException) as exc:
        await event_service.follow_event(db, uuid.uuid4(), uuid.uuid4())
    assert exc.value.status_code == 404
    assert db.rows == []
    assert db.commits == 0


@pytest.mark.asyncio
async def test_unfollow_removes_the_row():
    event_id, user_id = uuid.uuid4(), uuid.uuid4()
    row = EventFollow(user_id=user_id, event_id=event_id)
    db = _FakeDB(rows=[row])

    result = await event_service.unfollow_event(db, event_id, user_id)

    assert result["following"] is False
    assert result["event_id"] == str(event_id)
    assert db.rows == []
    assert db.deleted == [row]
    assert db.commits == 1


@pytest.mark.asyncio
async def test_unfollow_without_subscription_is_404():
    db = _FakeDB()
    with pytest.raises(HTTPException) as exc:
        await event_service.unfollow_event(db, uuid.uuid4(), uuid.uuid4())
    assert exc.value.status_code == 404
    assert db.commits == 0


def test_follow_routes_require_an_account():
    expected = {
        ("POST", "/api/v1/events/{event_id}/follow"),
        ("DELETE", "/api/v1/events/{event_id}/follow"),
    }
    found = set()
    for route in app.routes:
        for method in getattr(route, "methods", ()) or ():
            key = (method, route.path)
            if key in expected:
                dependencies = [d.call for d in route.dependant.dependencies]
                assert get_current_user in dependencies, f"{key} lost its auth gate"
                found.add(key)
    assert found == expected
