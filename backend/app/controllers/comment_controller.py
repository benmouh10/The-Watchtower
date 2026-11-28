"""
GlobeLens AI — CommentController
POST /events/{id}/comments | GET /events/{id}/comments
PUT  /comments/{id}         | DELETE /comments/{id}

Every handler here used to report success without touching the database:
POST answered 201 "Comment posted" while storing nothing, GET always returned
an empty list, and PUT/DELETE claimed edits and deletions that never happened.
The Comment table already existed and the admin router already supported
deleting a comment, so the feature was half-built rather than unimplemented.

Persistence and domain rules live in ``app.services.comment_service``.
"""
import uuid
from typing import Optional

from fastapi import APIRouter, Path, status, Depends, HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.auth_controller import get_current_user, get_current_user_optional
from app.core.database import get_db
from app.entities.models import Comment, User
from app.schemas.comment import (
    ArticleCommentsResponse,
    CommentOut,
    EventCommentsResponse,
)
from app.services import comment_service

router = APIRouter()

MAX_COMMENT_LENGTH = 4000


class CreateCommentRequest(BaseModel):
    content: str

    @field_validator("content")
    @classmethod
    def content_not_blank(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Comment content must not be empty")
        if len(trimmed) > MAX_COMMENT_LENGTH:
            raise ValueError(f"Comment must be at most {MAX_COMMENT_LENGTH} characters")
        return trimmed


def _parse_uuid(raw: str, label: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid {label} UUID")


def _serialize(comment: Comment) -> dict:
    return {
        "id": str(comment.id),
        "content": comment.content,
        "created_at": comment.created_at.isoformat() if comment.created_at else None,
        "event_id": str(comment.event_id) if comment.event_id else None,
        "article_id": str(comment.article_id) if comment.article_id else None,
        "user_id": str(comment.user_id),
        "author": comment.user.name if comment.user else "Deleted user",
    }


@router.post(
    "/events/{event_id}/comments",
    response_model=CommentOut,
    status_code=status.HTTP_201_CREATED,
    summary="Post a comment on an event"
)
async def create_comment(
    event_id: str = Path(...),
    payload: CreateCommentRequest = ...,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    comment = await comment_service.create_event_comment(
        db, _parse_uuid(event_id, "event"), payload.content, current_user
    )
    return {**_serialize(comment), "author": current_user.name}


@router.get("/events/{event_id}/comments", response_model=EventCommentsResponse, summary="Get all comments for an event")
async def get_event_comments(
    event_id: str = Path(...),
    db: AsyncSession = Depends(get_db)
):
    comments = await comment_service.list_event_comments(
        db, _parse_uuid(event_id, "event")
    )
    return {
        "event_id": event_id,
        "comments": [_serialize(c) for c in comments],
        "total": len(comments),
    }


@router.post(
    "/articles/{article_id}/comments",
    response_model=CommentOut,
    status_code=status.HTTP_201_CREATED,
    summary="Post a comment on a newsroom article"
)
async def create_article_comment(
    article_id: str = Path(...),
    payload: CreateCommentRequest = ...,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    comment = await comment_service.create_article_comment(
        db, _parse_uuid(article_id, "article"), payload.content, current_user
    )
    return {**_serialize(comment), "author": current_user.name}


@router.get("/articles/{article_id}/comments", response_model=ArticleCommentsResponse, summary="Get all comments for a newsroom article")
async def get_article_comments(
    article_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    comments = await comment_service.list_article_comments(
        db, _parse_uuid(article_id, "article"), current_user
    )
    return {
        "article_id": article_id,
        "comments": [_serialize(c) for c in comments],
        "total": len(comments),
    }


@router.put("/comments/{comment_id}", response_model=CommentOut, summary="Edit a comment (author only)")
async def update_comment(
    comment_id: str = Path(...),
    payload: CreateCommentRequest = ...,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    comment = await comment_service.update_comment(
        db, _parse_uuid(comment_id, "comment"), payload.content, current_user
    )
    return _serialize(comment)


@router.delete("/comments/{comment_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a comment")
async def delete_comment(
    comment_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    await comment_service.delete_comment(
        db, _parse_uuid(comment_id, "comment"), current_user
    )
    return None
