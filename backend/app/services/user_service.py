"""Persistence and engagement analytics for user accounts.

Controllers keep UUID parsing, authorization and response shaping; every query
and domain rule lives here.
"""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.entities.models import (
    Article,
    Bookmark,
    Event,
    ReadingList,
    ReadingListItem,
    Source,
    User,
)
from app.services.insights_service import weekly_bias_message


async def get_user(db: AsyncSession, user_uuid) -> User:
    user = await db.get(User, user_uuid)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


async def update_user(db: AsyncSession, user_uuid, values) -> User:
    user = await db.get(User, user_uuid)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if values.name is not None:
        cleaned = values.name.strip()
        if not cleaned:
            raise HTTPException(status_code=400, detail="Name cannot be empty")
        user.name = cleaned
    if values.preferred_topics is not None:
        user.preferred_topics = values.preferred_topics
    if values.preferred_countries is not None:
        user.preferred_countries = values.preferred_countries

    await db.commit()
    await db.refresh(user)
    return user


async def delete_user(db: AsyncSession, user_uuid) -> None:
    user = await db.get(User, user_uuid)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    await db.delete(user)
    await db.commit()


async def list_bookmarks(db: AsyncSession, user_uuid) -> list[Bookmark]:
    return (await db.execute(select(Bookmark).where(Bookmark.user_id == user_uuid))).scalars().all()


async def add_bookmark(db: AsyncSession, user_uuid, event_uuid) -> bool:
    """Return True when the bookmark was newly created, False if it existed."""
    if not await db.get(Event, event_uuid):
        raise HTTPException(status_code=404, detail="Event not found")

    existing = (
        await db.execute(
            select(Bookmark).where(
                Bookmark.user_id == user_uuid, Bookmark.event_id == event_uuid
            )
        )
    ).scalars().first()
    if existing:
        return False

    db.add(Bookmark(user_id=user_uuid, event_id=event_uuid))
    await db.commit()
    return True


async def remove_bookmark(db: AsyncSession, user_uuid, event_uuid) -> None:
    bookmark = (
        await db.execute(
            select(Bookmark).where(
                Bookmark.user_id == user_uuid, Bookmark.event_id == event_uuid
            )
        )
    ).scalars().first()
    if not bookmark:
        raise HTTPException(status_code=404, detail="Bookmark not found")

    await db.delete(bookmark)
    await db.commit()


async def reading_stats(db: AsyncSession, user_uuid) -> dict:
    """Compute honest engagement figures from bookmarks plus reading-list items.

    Saves are the only per-user reading signal recorded; nothing here claims the
    user "read" an event. With no saves the counts are zero — no canned values.
    """
    bookmark_saves = select(
        Bookmark.event_id.label("event_id"),
        Bookmark.created_at.label("saved_at"),
    ).where(Bookmark.user_id == user_uuid)
    list_saves = (
        select(
            ReadingListItem.event_id.label("event_id"),
            ReadingListItem.created_at.label("saved_at"),
        )
        .join(ReadingList, ReadingList.id == ReadingListItem.list_id)
        .where(ReadingList.user_id == user_uuid, ReadingListItem.event_id.isnot(None))
    )
    saves = union_all(bookmark_saves, list_saves).subquery()
    save_rows = (await db.execute(select(saves.c.event_id, saves.c.saved_at))).all()

    # Earliest save wins, so an event added to a list weeks ago and re-saved
    # today is dated to when it first became part of the user's reading.
    saved_at: dict = {}
    for event_id, timestamp in save_rows:
        if event_id is None:
            continue
        existing = saved_at.get(event_id)
        if existing is None or (timestamp is not None and timestamp < existing):
            saved_at[event_id] = timestamp

    event_ids = list(saved_at.keys())
    total = len(event_ids)

    now = datetime.now(timezone.utc)
    weekly_ids = {
        event_id
        for event_id, timestamp in saved_at.items()
        if timestamp is not None and timestamp >= now - timedelta(days=7)
    }

    bias_distribution: dict[str, int] = {}
    bias_distribution_7d: dict[str, int] = {}
    topic_distribution: dict[str, int] = {}
    weekly_message = None

    if event_ids:
        # One row per (saved event, source lean). Selecting event_id, not
        # created_at: two events saved in the same transaction share a
        # timestamp, so counting distinct timestamps undercounts saved events.
        lean_rows = (
            await db.execute(
                select(Event.id, Source.bias_lean)
                .join(Article, Article.event_id == Event.id)
                .join(Source, Source.id == Article.source_id)
                .where(Event.id.in_(event_ids))
                .distinct(Event.id, Source.bias_lean)
            )
        ).all()

        # An event saved from several outlets contributes once to each lean it
        # draws on, so leans are counted as coverage of saved events, not as a
        # partition of them.
        leans_per_event: dict = {}
        for event_id, lean in lean_rows:
            if lean is None:
                continue
            name = lean.name if hasattr(lean, "name") else str(lean)
            leans_per_event.setdefault(event_id, set()).add(name)
            bias_distribution[name] = bias_distribution.get(name, 0) + 1
            if event_id in weekly_ids:
                bias_distribution_7d[name] = bias_distribution_7d.get(name, 0) + 1

        topic_rows = (
            await db.execute(select(Event.topic).where(Event.id.in_(event_ids)))
        ).all()
        for (topic,) in topic_rows:
            if topic:
                topic_distribution[topic] = topic_distribution.get(topic, 0) + 1

        weekly_message = weekly_bias_message(weekly_ids, leans_per_event)

    gamification_message = None
    if total >= 5 and bias_distribution:
        # Name the least-covered lean rather than asserting a conclusion about
        # the reader. A single saved article proves nothing about their habits.
        least = min(bias_distribution.items(), key=lambda kv: kv[1])
        share = round((least[1] / total) * 100)
        if share < 20 and len(bias_distribution) > 1:
            gamification_message = (
                f"{share}% of your saved events came from "
                f"{least[0].replace('_', ' ').lower()} sources. "
                f"Sources further from that lean are in the source list."
            )

    return {
        "total_events_saved": total,
        "saved_last_7_days": len(weekly_ids),
        "bias_distribution": bias_distribution,
        "bias_distribution_7d": bias_distribution_7d,
        "topic_distribution": topic_distribution,
        "weekly_bias_message": weekly_message,
        "gamification_message": gamification_message,
    }
