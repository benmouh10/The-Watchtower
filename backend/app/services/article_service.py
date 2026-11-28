"""Persistence and editorial rules for newsroom and pipeline articles.

Two kinds of rows share the table: PIPELINE wire copy (public on arrival) and
AUTHORED pieces (draft until a journalist or admin publishes them). Those rules
are enforced here, not in the HTTP layer.
"""
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.entities.models import (
    Article,
    ArticleOrigin,
    Event,
    ProcessingStatus,
    PublicationStatus,
    User,
    UserRole,
)
from app.services import audio_signing
from app.services.scraper_service import ScraperService


def _role_of(user) -> str:
    return user.role.value if hasattr(user.role, "value") else user.role


def require_editor(current_user: User) -> None:
    """Content edits are open to journalists and admins."""
    if _role_of(current_user) not in (UserRole.ADMIN.value, UserRole.JOURNALIST.value):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Journalist or admin role required to modify articles",
        )


def require_admin_for_sync(current_user: User) -> None:
    """Ingestion is infrastructure, not an editorial action."""
    if _role_of(current_user) != UserRole.ADMIN.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators can sync articles",
        )


def require_owner_or_admin(article: Article, current_user: User) -> None:
    """Authored articles belong to their writer; pipeline rows are shared copy."""
    if article.origin != ArticleOrigin.AUTHORED:
        return
    if _role_of(current_user) == UserRole.ADMIN.value:
        return
    if article.author_id == current_user.id:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Only the author or an admin can modify this article",
    )


def require_audio_access(article: Article, listener) -> None:
    """Draft visibility for playback, for a session user or a signed listener."""
    if (
        article.origin == ArticleOrigin.AUTHORED
        and article.publication_status == PublicationStatus.DRAFT
    ):
        is_owner = listener is not None and article.author_id == listener.id
        is_admin = listener is not None and _role_of(listener) == UserRole.ADMIN.value
        if not (is_owner or is_admin):
            # 404, not 403: an unpublished piece must not be probeable.
            raise HTTPException(status_code=404, detail="Article not found")


def is_visible(article: Article, current_user: Optional[User]) -> bool:
    if (
        article.origin == ArticleOrigin.AUTHORED
        and article.publication_status == PublicationStatus.DRAFT
    ):
        return current_user is not None and (
            article.author_id == current_user.id
            or _role_of(current_user) == UserRole.ADMIN.value
        )
    return True


async def _load_article(db: AsyncSession, article_uuid: uuid.UUID) -> Optional[Article]:
    """Load one article with every relationship the serializer reads.

    A bare db.get() leaves source/author as lazy loads, which raise
    MissingGreenlet under async SQLAlchemy the moment the serializer reads them.
    """
    result = await db.execute(
        select(Article)
        .where(Article.id == article_uuid)
        .options(
            selectinload(Article.source),
            selectinload(Article.author),
            selectinload(Article.event).selectinload(Event.illustration),
        )
    )
    return result.scalar_one_or_none()


async def load_article(db: AsyncSession, article_uuid: uuid.UUID) -> Article:
    article = await _load_article(db, article_uuid)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")
    return article


async def load_visible_article(
    db: AsyncSession, article_uuid: uuid.UUID, current_user: Optional[User]
) -> Article:
    article = await load_article(db, article_uuid)
    if not is_visible(article, current_user):
        raise HTTPException(status_code=404, detail="Article not found")
    return article


async def my_articles(db: AsyncSession, author_id) -> list[Article]:
    rows = (
        await db.execute(
            select(Article)
            .where(Article.author_id == author_id, Article.origin == ArticleOrigin.AUTHORED)
            .options(
                selectinload(Article.author),
                selectinload(Article.event).selectinload(Event.illustration),
            )
            .order_by(Article.created_at.desc())
        )
    ).scalars().all()
    return list(rows)


async def authored_feed(
    db: AsyncSession, page: int, limit: int
) -> tuple[list[Article], int]:
    """Public feed of published, non-hidden newsroom pieces."""
    offset = (page - 1) * limit
    filters = (
        Article.origin == ArticleOrigin.AUTHORED,
        Article.publication_status == PublicationStatus.PUBLISHED,
        Article.is_hidden.is_(False),
    )
    rows = (
        await db.execute(
            select(Article)
            .where(*filters)
            .options(
                selectinload(Article.author),
                selectinload(Article.event).selectinload(Event.illustration),
            )
            .order_by(
                Article.published_at.desc().nullslast(), Article.created_at.desc()
            )
            .offset(offset)
            .limit(limit)
        )
    ).scalars().all()
    total = await db.scalar(
        select(func.count()).select_from(Article).where(*filters)
    ) or 0
    return list(rows), int(total)


async def create_article(
    db: AsyncSession, *, title: str, content: str, url: Optional[str], author_id
) -> Article:
    article = Article(
        title=title,
        content=content,
        url=url,
        origin=ArticleOrigin.AUTHORED,
        publication_status=PublicationStatus.DRAFT,
        # Authored pieces never enter the scraping/embedding pipeline, so they
        # are considered fully processed and carry no event until linked.
        processing_status=ProcessingStatus.PROCESSED,
        author_id=author_id,
    )
    db.add(article)
    await db.commit()
    return await load_article(db, article.id)


async def update_article(
    db: AsyncSession, article_uuid: uuid.UUID, values: dict, current_user: User
) -> Article:
    article = await load_article(db, article_uuid)
    require_owner_or_admin(article, current_user)

    # Keys are only present when the caller actually supplied them; an empty
    # string URL is intentionally stored as NULL by the controller validator.
    if "title" in values:
        article.title = values["title"]
    if "content" in values:
        article.content = values["content"]
    if "url" in values:
        article.url = values["url"]

    await db.commit()
    return await load_article(db, article_uuid)


async def delete_article(
    db: AsyncSession, article_uuid: uuid.UUID, current_user: User
) -> None:
    article = await load_article(db, article_uuid)
    require_owner_or_admin(article, current_user)
    await db.delete(article)
    await db.commit()


async def set_publication_status(
    db: AsyncSession, article_uuid: uuid.UUID, publish: bool, current_user: User
) -> Article:
    article = await load_article(db, article_uuid)
    if article.origin != ArticleOrigin.AUTHORED:
        raise HTTPException(
            status_code=400,
            detail="Only newsroom-authored articles can be published",
        )
    require_owner_or_admin(article, current_user)

    if publish:
        article.publication_status = PublicationStatus.PUBLISHED
        if article.published_at is None:
            article.published_at = datetime.now(timezone.utc)
    else:
        article.publication_status = PublicationStatus.DRAFT

    await db.commit()

    if publish:
        # Warm narration in the background: nobody waits on speech synthesis
        # for a piece that was just published.
        from app.services.narration_warmer import narration_warmer

        narration_warmer.enqueue_article(article_uuid)

    return await load_article(db, article_uuid)


async def get_article_or_404(db: AsyncSession, article_uuid: uuid.UUID) -> Article:
    """Load an article for playback before resolving the listener."""
    article = await db.get(Article, article_uuid)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")
    return article


async def mint_audio_url(
    db: AsyncSession, article_uuid: uuid.UUID, current_user: User
) -> dict:
    article = await db.get(Article, article_uuid)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")
    # Signed tokens carry the caller's role, so minting must enforce the same
    # visibility before handing out a link that bypasses the session.
    require_audio_access(article, current_user)
    return audio_signing.issue(
        f"article:{article_uuid}",
        current_user.id,
        _role_of(current_user),
        settings.AUDIO_URL_TTL_SECONDS,
    )


def sync_pipeline():
    """Return the ingestion coroutine for the controller's BackgroundTasks."""
    return ScraperService().run_pipeline
