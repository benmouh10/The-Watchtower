"""Data access for the rolling topic-trends endpoint.

``insights_service`` stays pure (no database or framework imports); this module
owns the two grouped counts and the comparison window so the controller does
not touch SQL.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.entities.models import Event
from app.services.insights_service import build_topic_trends


async def topic_trends(
    db: AsyncSession, window_days: int, limit: int, now: datetime | None = None
) -> dict:
    """Compare topic coverage in the last ``window_days`` against the window before it."""
    now = now or datetime.now(timezone.utc)
    current_start = now - timedelta(days=window_days)
    previous_start = current_start - timedelta(days=window_days)

    async def topic_counts(start: datetime, end: datetime) -> dict[str, int]:
        query = (
            select(Event.topic, func.count(Event.id))
            .where(
                Event.status == "PROCESSED",
                Event.topic.isnot(None),
                Event.created_at >= start,
                Event.created_at < end,
            )
            .group_by(Event.topic)
        )
        return {topic: int(count) for topic, count in (await db.execute(query)).all()}

    current = await topic_counts(current_start, now)
    previous = await topic_counts(previous_start, current_start)

    return {
        "window_days": window_days,
        "current_start": current_start.isoformat(),
        "current_end": now.isoformat(),
        "previous_start": previous_start.isoformat(),
        "previous_end": current_start.isoformat(),
        "topics": build_topic_trends(current, previous, limit),
    }
