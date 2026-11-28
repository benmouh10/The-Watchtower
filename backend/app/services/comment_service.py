"""Data access and domain rules for comments.

The controller validates input, delegates here, and shapes the response. No
HTTP or presentation concern belongs in this module except domain-level
``HTTPException`` mapping, which keeps the handlers linear.
"""
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.entities.models import (
    Article,
    ArticleOrigin,
    Comment,
    Event,
    PublicationStatus,
    User,
    UserRole,
)


def _is_admin(user) -> bool:
    if user is None:
        return False
    role = user.role.value if hasattr(user.role, "value") else user.role
    return role == UserRole.ADMIN.value


async def _load_commentable_article(
    db: AsyncSession, article_uuid: uuid.UUID, current_user
) -> Article:
    """Return the article if its discussion is open, else raise 404.

    Draft newsroom pieces stay invisible to everyone but their author and
    admins, exactly as they are on the article endpoint itself.
    """
    article = await db.get(Article, article_uuid)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    is_draft = (
        article.origin == ArticleOrigin.AUTHORED
        and article.publication_status == PublicationStatus.DRAFT
    )
    if is_draft:
        is_owner = current_user is not None and article.author_id == current_user.id
        if not (is_owner or _is_admin(current_user)):
            raise HTTPException(status_code=404, detail="Article not found")
    return article


async def create_event_comment(
    db: AsyncSession, event_uuid: uuid.UUID, content: str, user: User
) -> Comment:
    if not await db.get(Event, event_uuid):
        raise HTTPException(status_code=404, detail="Event not found")

    comment = Comment(content=content, event_id=event_uuid, user_id=user.id)
    db.add(comment)
    await db.commit()
    await db.refresh(comment)
    return comment


async def list_event_comments(db: AsyncSession, event_uuid: uuid.UUID) -> list[Comment]:
    if not await db.get(Event, event_uuid):
        raise HTTPException(status_code=404, detail="Event not found")

    result = await db.execute(
        select(Comment)
        .where(Comment.event_id == event_uuid)
        .options(selectinload(Comment.user))
        .order_by(Comment.created_at.asc())
    )
    return result.scalars().all()


async def create_article_comment(
    db: AsyncSession, article_uuid: uuid.UUID, content: str, user: User
) -> Comment:
    await _load_commentable_article(db, article_uuid, user)

    comment = Comment(content=content, article_id=article_uuid, user_id=user.id)
    db.add(comment)
    await db.commit()
    await db.refresh(comment)
    return comment


async def list_article_comments(
    db: AsyncSession, article_uuid: uuid.UUID, current_user
) -> list[Comment]:
    await _load_commentable_article(db, article_uuid, current_user)

    result = await db.execute(
        select(Comment)
        .where(Comment.article_id == article_uuid)
        .options(selectinload(Comment.user))
        .order_by(Comment.created_at.asc())
    )
    return result.scalars().all()


async def update_comment(
    db: AsyncSession, comment_uuid: uuid.UUID, content: str, user: User
) -> Comment:
    comment = await db.get(Comment, comment_uuid)
    if not comment:
        raise HTTPException(status_code=404, detail="Comment not found")

    if comment.user_id != user.id:
        raise HTTPException(status_code=403, detail="You can only edit your own comments")

    comment.content = content
    await db.commit()
    await db.refresh(comment)
    return comment


async def delete_comment(db: AsyncSession, comment_uuid: uuid.UUID, user: User) -> None:
    comment = await db.get(Comment, comment_uuid)
    if not comment:
        raise HTTPException(status_code=404, detail="Comment not found")

    if comment.user_id != user.id and not _is_admin(user):
        raise HTTPException(status_code=403, detail="You can only delete your own comments")

    await db.delete(comment)
    await db.commit()
