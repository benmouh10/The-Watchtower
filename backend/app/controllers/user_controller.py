"""
GlobeLens AI — UserController
GET /users/{id} | PUT /users/{id} | DELETE /users/{id}

UUID parsing, authorization and response shaping stay here; persistence and
engagement analytics live in ``app.services.user_service``.
"""
import uuid

from fastapi import APIRouter, Path, Depends, HTTPException
from pydantic import BaseModel
from typing import List, Optional
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.controllers.auth_controller import get_current_user
from app.entities.models import User
from app.services import user_service

router = APIRouter()


class UpdateUserRequest(BaseModel):
    name: Optional[str] = None
    preferred_topics: Optional[List[str]] = None
    preferred_countries: Optional[List[str]] = None


def _parse_uuid(raw: str) -> uuid.UUID:
    """Path segments arrive as strings; a malformed id is a client error."""
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid user UUID")


def _parse_uuids(*raw: str) -> tuple[uuid.UUID, ...]:
    try:
        return tuple(uuid.UUID(value) for value in raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid UUID")


def _require_self_or_admin(current_user: User, target_id: uuid.UUID) -> None:
    """
    A user may only touch their own account unless they are an admin.

    Every route in this controller goes through here. The profile, update and
    delete endpoints previously had no authorisation whatsoever.
    """
    role = current_user.role.value if hasattr(current_user.role, "value") else current_user.role
    if role != "ADMIN" and current_user.id != target_id:
        raise HTTPException(status_code=403, detail="Access denied")


@router.get("/{user_id}", summary="Get user profile by ID")
async def get_user(
    user_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Return the stored profile (never a placeholder)."""
    user_uuid = _parse_uuid(user_id)
    _require_self_or_admin(current_user, user_uuid)
    user = await user_service.get_user(db, user_uuid)

    return {
        "id": str(user.id),
        "name": user.name,
        "email": user.email,
        "role": user.role.value if hasattr(user.role, "value") else user.role,
        "preferred_topics": list(user.preferred_topics or []),
        "preferred_countries": list(user.preferred_countries or []),
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


@router.put("/{user_id}", summary="Update user profile and preferences")
async def update_user(
    user_id: str = Path(...),
    payload: UpdateUserRequest = ...,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    user_uuid = _parse_uuid(user_id)
    _require_self_or_admin(current_user, user_uuid)
    user = await user_service.update_user(db, user_uuid, payload)

    return {
        "message": "User updated",
        "id": str(user.id),
        "name": user.name,
        "preferred_topics": list(user.preferred_topics or []),
        "preferred_countries": list(user.preferred_countries or []),
    }


@router.delete("/{user_id}", status_code=204, summary="Delete user account")
async def delete_user(
    user_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    user_uuid = _parse_uuid(user_id)
    _require_self_or_admin(current_user, user_uuid)
    await user_service.delete_user(db, user_uuid)
    return None


class BookmarkRequest(BaseModel):
    event_id: str


@router.get("/{user_id}/bookmarks", summary="Get user bookmarks")
async def get_bookmarks(
    user_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    user_uuid = _parse_uuid(user_id)
    _require_self_or_admin(current_user, user_uuid)
    bookmarks = await user_service.list_bookmarks(db, user_uuid)
    return {
        "bookmarks": [
            {"event_id": str(b.event_id), "created_at": b.created_at.isoformat()}
            for b in bookmarks
        ]
    }


@router.post("/{user_id}/bookmarks", summary="Add a bookmark")
async def add_bookmark(
    payload: BookmarkRequest,
    user_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    user_uuid, event_uuid = _parse_uuids(user_id, payload.event_id)
    _require_self_or_admin(current_user, user_uuid)
    created = await user_service.add_bookmark(db, user_uuid, event_uuid)
    return {"message": "Bookmark added" if created else "Already bookmarked"}


@router.delete("/{user_id}/bookmarks/{event_id}", summary="Remove a bookmark")
async def remove_bookmark(
    user_id: str = Path(...),
    event_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    user_uuid, event_uuid = _parse_uuids(user_id, event_id)
    _require_self_or_admin(current_user, user_uuid)
    await user_service.remove_bookmark(db, user_uuid, event_uuid)
    return {"message": "Bookmark removed"}


@router.get("/{user_id}/reading-stats", summary="Get user engagement stats")
async def get_reading_stats(
    user_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    user_uuid = _parse_uuid(user_id)
    _require_self_or_admin(current_user, user_uuid)
    stats = await user_service.reading_stats(db, user_uuid)
    return {"user_id": user_id, **stats}
