"""
GlobeLens AI — ArticleController
GET  /articles/{id} | /articles/{id}/audio | /articles/mine | /articles/authored
POST /articles | /articles/{id}/publish | /articles/{id}/unpublish | /articles/sync
PUT  /articles/{id} | DELETE /articles/{id}

Two kinds of rows share the article table:

* PIPELINE — collected by the scraper, published on arrival, editable by any
  journalist or admin.
* AUTHORED — written in the newsroom by a journalist. They start as DRAFT and
  are only publicly readable once published; only their author (or an admin)
  may edit, publish or delete them.

Validation, persistence and editorial rules live in ``app.services.article_service``;
this module shapes responses and streams audio.
"""
import re
import uuid
from typing import Optional

from fastapi import APIRouter, Path, Query, status, Depends, BackgroundTasks, HTTPException
from fastapi.responses import Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.auth_controller import (
    bearer,
    get_current_user,
    get_current_user_optional,
    resolve_listener,
)
from app.core.database import get_db
from app.entities.models import User
from app.schemas.article import (
    ArticleFeedResponse,
    ArticleListResponse,
    ArticleMessageResponse,
    ArticleOut,
)
from app.schemas.audio import AudioUrlResponse
from app.schemas.common import StatusResponse
from app.services import article_service
from app.services.illustration_service import illustration_payload
from app.services.tts_service import (
    TTSUnavailable,
    article_narration_text,
    audio_extension,
    tts_service,
)

router = APIRouter()


class CreateArticleRequest(BaseModel):
    title: str
    content: str
    url: Optional[str] = None


class UpdateArticleRequest(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    url: Optional[str] = None


def _parse_uuid(raw: str, label: str = "article") -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid {label} UUID")


def _serialize(article) -> dict:
    """Shape one article row for the API, including source and author."""
    source = getattr(article, "source", None)
    author = getattr(article, "author", None)
    origin = article.origin.value if hasattr(article.origin, "value") else article.origin
    publication_status = (
        article.publication_status.value
        if hasattr(article.publication_status, "value")
        else article.publication_status
    )
    return {
        "id": str(article.id),
        "title": article.title,
        "content": article.content,
        "url": article.url,
        "published_at": article.published_at.isoformat() if article.published_at else None,
        "created_at": article.created_at.isoformat() if article.created_at else None,
        "event_id": str(article.event_id) if article.event_id else None,
        "is_hidden": article.is_hidden,
        "processing_status": (
            article.processing_status.value
            if hasattr(article.processing_status, "value")
            else article.processing_status
        ),
        "origin": origin,
        "publication_status": publication_status,
        "author": {"id": str(author.id), "name": author.name} if author else None,
        "source": (
            {
                "id": str(source.id),
                "name": source.name,
                "url": source.url,
                "country": source.country,
                "credibility_score": source.credibility_score,
            }
            if source
            else None
        ),
        # Artwork belongs to the event, so articles reuse it rather than paying
        # for a second image of the same story.
        "illustration": illustration_payload(
            article.event.illustration if article.event else None
        ),
    }


def _validate_url(url: Optional[str]) -> Optional[str]:
    """Input validation stays at the edge; the service stores what we return."""
    if url is None:
        return None
    cleaned = url.strip()
    if not cleaned:
        return None
    if not cleaned.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="url must be http(s)")
    return cleaned


async def _stream_narration(service, text: str, title: str):
    """Answer with a progressively streamed recording, or a buffered one.

    Streaming removes the wait: the first chunk is synthesised before the
    response headers go out, so a provider failure still surfaces as 502, and
    the rest arrives while the clip is already playing.
    """
    stem = re.sub(r"[^a-zA-Z0-9]+", "-", title).strip("-").lower()[:60]
    headers = {
        "Cache-Control": "private, max-age=3600",
        "Content-Disposition": f'inline; filename="{stem or "narration"}.mp3"',
    }

    if not service.streams_progressively:
        try:
            audio, media_type = await service.narrate(text)
        except TTSUnavailable as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        headers["Content-Disposition"] = (
            f'inline; filename="{stem or "narration"}{audio_extension(media_type)}"'
        )
        return Response(content=audio, media_type=media_type, headers=headers)

    stream = service.iter_audio(text)
    try:
        first_chunk = await anext(stream)
    except TTSUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except StopAsyncIteration:
        # Headers are not out yet, so this can still be reported honestly.
        await stream.aclose()
        raise HTTPException(status_code=502, detail="Speech synthesis produced no audio")

    async def body():
        yield first_chunk
        async for part in stream:
            yield part

    return StreamingResponse(body(), media_type="audio/mpeg", headers=headers)


# ── Static paths first: /mine and /authored must not be captured by /{id} ──────
@router.get("/mine", response_model=ArticleListResponse, summary="List the articles authored by the caller")
async def list_my_articles(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Drafts and published pieces written by the signed-in journalist/admin."""
    article_service.require_editor(current_user)
    articles = await article_service.my_articles(db, current_user.id)
    return {"articles": [_serialize(a) for a in articles]}


@router.get("/authored", response_model=ArticleFeedResponse, summary="List published newsroom articles (public)")
async def list_authored_articles(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    """Public feed of published, non-hidden pieces written in the newsroom."""
    articles, total = await article_service.authored_feed(db, page, limit)
    return {
        "articles": [_serialize(a) for a in articles],
        "page": page,
        "limit": limit,
        "total": total,
    }


@router.get("/{article_id}", response_model=ArticleOut, summary="Get article by ID")
async def get_article(
    article_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """Return the stored article; drafts are visible only to author or admin."""
    article = await article_service.load_visible_article(
        db, _parse_uuid(article_id), current_user
    )
    return _serialize(article)


@router.post("", response_model=ArticleOut, status_code=status.HTTP_201_CREATED, summary="Write a new article (Journalist)")
async def create_article(
    payload: CreateArticleRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create an authored draft. Only journalists and admins may write."""
    article_service.require_editor(current_user)

    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Title cannot be empty")
    content = payload.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="Content cannot be empty")

    article = await article_service.create_article(
        db,
        title=title,
        content=content,
        url=_validate_url(payload.url),
        author_id=current_user.id,
    )
    return _serialize(article)


@router.put("/{article_id}", response_model=ArticleMessageResponse, summary="Update article content (Journalist/Admin)")
async def update_article(
    payload: UpdateArticleRequest,
    article_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Persist edited fields, respecting authored-article ownership."""
    article_service.require_editor(current_user)

    values = {}
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="Title cannot be empty")
        values["title"] = title
    if payload.content is not None:
        values["content"] = payload.content
    if payload.url is not None:
        values["url"] = _validate_url(payload.url)

    article = await article_service.update_article(
        db, _parse_uuid(article_id), values, current_user
    )
    return {"message": "Article updated", **_serialize(article)}


@router.delete("/{article_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete article")
async def delete_article(
    article_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Delete, restricted to editors (and, for authored rows, the author)."""
    article_service.require_editor(current_user)
    await article_service.delete_article(db, _parse_uuid(article_id), current_user)
    return None


@router.post("/{article_id}/publish", response_model=ArticleMessageResponse, summary="Publish an authored article")
async def publish_article(
    article_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Move an authored draft into the public feed."""
    return await _set_publication_status(article_id, True, db, current_user)


@router.post("/{article_id}/unpublish", response_model=ArticleMessageResponse, summary="Return an authored article to draft")
async def unpublish_article(
    article_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Hide an authored article again without deleting it."""
    return await _set_publication_status(article_id, False, db, current_user)


async def _set_publication_status(
    article_id: str, publish: bool, db: AsyncSession, current_user: User
) -> dict:
    article_service.require_editor(current_user)
    article = await article_service.set_publication_status(
        db, _parse_uuid(article_id), publish, current_user
    )
    return {
        "message": "Article published" if publish else "Article unpublished",
        **_serialize(article),
    }


@router.get("/{article_id}/audio/url", response_model=AudioUrlResponse, summary="Mint a signed playback URL for an article")
async def get_article_audio_url(
    article_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return a short-lived token scoped to this article and this listener."""
    minted = await article_service.mint_audio_url(
        db, _parse_uuid(article_id), current_user
    )
    return {"token": minted["token"], "expires_at": minted["expires_at"]}


@router.get("/{article_id}/audio", summary="Get audio narration for an article")
async def get_article_audio(
    article_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    sig: Optional[str] = Query(
        None, description="Signed playback token; alternative to the Authorization header"
    ),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer),
):
    """Stream the article body as MP3, cached by content hash."""
    article_uuid = _parse_uuid(article_id)
    article = await article_service.get_article_or_404(db, article_uuid)
    listener = await resolve_listener(f"article:{article_uuid}", sig, credentials, db)
    article_service.require_audio_access(article, listener)

    if not tts_service.configured:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Text-to-speech is not configured: set TTS_PROVIDER and its API key.",
        )

    return await _stream_narration(
        tts_service, article_narration_text(article), article.title or "article"
    )


@router.post("/sync", response_model=StatusResponse, status_code=status.HTTP_202_ACCEPTED, summary="Trigger RSS & Playwright scraping sync pipeline (Admin)")
async def sync_articles(
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
):
    """Trigger asynchronous ingestion. Admin only: infrastructure, not editorial."""
    article_service.require_admin_for_sync(current_user)
    background_tasks.add_task(article_service.sync_pipeline())
    return {"status": "sync_initiated"}
