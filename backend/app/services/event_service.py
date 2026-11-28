"""Data access and domain rules for event feeds and event audio.

Controllers parse path parameters and shape responses; every query, provider
call and policy decision lives here.
"""
import uuid
from datetime import datetime
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.entities.models import Article, BiasLean, Event
from app.services import audio_signing


def _with_cards(query):
    """Eager-load what the list serializers read (no lazy IO in async code)."""
    return query.options(selectinload(Event.articles), selectinload(Event.illustration))


def _parse_uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid event UUID format")


async def list_events(
    db: AsyncSession,
    *,
    page: int,
    limit: int,
    topic: Optional[str],
    country: Optional[str],
    bias_lean: Optional[str],
    min_score: Optional[float],
    start_date: Optional[str],
    end_date: Optional[str],
) -> tuple[list[Event], int]:
    """Return one page of PROCESSED events plus the unpaginated total."""
    offset = (page - 1) * limit
    base = select(Event).where(Event.status == "PROCESSED")

    if topic:
        base = base.where(Event.topic.ilike(topic))
    if country:
        base = base.where(Event.country.ilike(country))
    if min_score is not None:
        base = base.where(Event.importance_score >= min_score)
    if bias_lean:
        try:
            base = base.where(Event.bias_lean == BiasLean[bias_lean.upper()])
        except KeyError:
            # Unknown lean is an empty filter, not a server error, so the rest
            # of the feed stays usable.
            pass
    if start_date:
        try:
            base = base.where(Event.created_at >= datetime.fromisoformat(start_date))
        except ValueError:
            pass
    if end_date:
        try:
            base = base.where(Event.created_at <= datetime.fromisoformat(end_date))
        except ValueError:
            pass

    total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = (
        await db.execute(
            _with_cards(base).order_by(Event.created_at.desc()).offset(offset).limit(limit)
        )
    ).scalars().all()
    return list(rows), int(total)


async def trending(db: AsyncSession, limit: int) -> list[Event]:
    rows = (
        await db.execute(
            _with_cards(select(Event).where(Event.status == "PROCESSED"))
            .order_by(Event.importance_score.desc().nullslast(), Event.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return list(rows)


async def latest(db: AsyncSession, limit: int) -> list[Event]:
    rows = (
        await db.execute(
            _with_cards(select(Event).where(Event.status == "PROCESSED"))
            .order_by(Event.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return list(rows)


async def map_events(db: AsyncSession) -> list[Event]:
    rows = (
        await db.execute(
            _with_cards(
                select(Event).where(
                    Event.status == "PROCESSED",
                    Event.latitude.isnot(None),
                    Event.longitude.isnot(None),
                )
            )
        )
    ).scalars().all()
    return list(rows)


async def events_by_country(db: AsyncSession, country: str, limit: int) -> list[Event]:
    needle = country.strip()
    if not needle:
        raise HTTPException(status_code=400, detail="Country must not be empty")
    rows = (
        await db.execute(
            _with_cards(
                select(Event).where(
                    Event.status == "PROCESSED",
                    func.lower(Event.country) == needle.lower(),
                )
            )
            .order_by(Event.importance_score.desc().nullslast(), Event.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return list(rows)


async def events_by_topic(db: AsyncSession, topic: str, limit: int) -> list[Event]:
    needle = topic.strip()
    if not needle:
        raise HTTPException(status_code=400, detail="Topic must not be empty")
    rows = (
        await db.execute(
            _with_cards(
                select(Event).where(
                    Event.status == "PROCESSED",
                    func.lower(Event.topic) == needle.lower(),
                )
            )
            .order_by(Event.importance_score.desc().nullslast(), Event.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return list(rows)


async def get_event(db: AsyncSession, event_uuid: uuid.UUID) -> Event:
    """Load one event with articles/sources, contradictions and illustration."""
    result = await db.execute(
        select(Event)
        .where(Event.id == event_uuid)
        .options(
            selectinload(Event.articles).selectinload(Article.source),
            selectinload(Event.contradictions),
            selectinload(Event.illustration),
        )
    )
    event = result.scalars().first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    return event


async def event_exists(db: AsyncSession, event_uuid: uuid.UUID) -> bool:
    return await db.scalar(select(Event.id).where(Event.id == event_uuid)) is not None


async def mint_audio_url(
    db: AsyncSession, event_uuid: uuid.UUID, user_id, role: str
) -> dict:
    """Issue a scoped playback token, after checking the event still exists."""
    if not await event_exists(db, event_uuid):
        raise HTTPException(status_code=404, detail="Event not found")
    return audio_signing.issue(
        f"event:{event_uuid}", user_id, role, settings.AUDIO_URL_TTL_SECONDS
    )


async def narration_source(db: AsyncSession, event_uuid: uuid.UUID) -> tuple[str, str]:
    """Return (title, summary) for the editorial synthesis, or raise 404."""
    row = (
        await db.execute(
            select(Event.title, Event.summary).where(Event.id == event_uuid)
        )
    ).first()
    if row is None or row.summary is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return row.title or "Event briefing", row.summary


async def related_events(db: AsyncSession, event_uuid: uuid.UUID) -> list[Event]:
    """Five most recent processed events sharing the same topic, excluding itself."""
    event = await db.get(Event, event_uuid)
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")

    rows = (
        await db.execute(
            select(Event)
            .where(
                Event.id != event_uuid,
                Event.status == "PROCESSED",
                Event.topic == event.topic,
            )
            .order_by(Event.created_at.desc())
            .limit(5)
        )
    ).scalars().all()
    return list(rows)


async def analyze_facts(db: AsyncSession, event_uuid: uuid.UUID) -> dict:
    """Run the credibility LLM over the reconciled summary, if there is one."""
    event = await db.get(Event, event_uuid)
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    if not event.summary:
        return {"error": "No summary available to fact check"}

    from app.services.llm_service import LLMService

    try:
        return (await LLMService().analyze_claim_credibility(event.summary)).model_dump()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


__all__ = [
    "list_events",
    "trending",
    "latest",
    "map_events",
    "events_by_country",
    "events_by_topic",
    "get_event",
    "event_exists",
    "mint_audio_url",
    "narration_source",
    "related_events",
    "analyze_facts",
    "_parse_uuid",
]
