"""Persistence and invariants for named, ordered reading lists."""
import uuid

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.entities.models import Article, Event, ReadingList, ReadingListItem


def _name(value: str | None) -> str:
    name = (value or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name cannot be empty")
    return name


async def get_list(
    db: AsyncSession, user_uuid: uuid.UUID, list_uuid: uuid.UUID
) -> ReadingList:
    rl = await db.get(ReadingList, list_uuid)
    if not rl or rl.user_id != user_uuid:
        raise HTTPException(status_code=404, detail="Reading list not found")
    return rl


async def list_lists(
    db: AsyncSession, user_uuid: uuid.UUID
) -> list[tuple[ReadingList, int]]:
    counts = dict(
        (
            await db.execute(
                select(ReadingListItem.list_id, func.count(ReadingListItem.id))
                .group_by(ReadingListItem.list_id)
            )
        ).all()
    )
    lists = (
        await db.execute(
            select(ReadingList)
            .where(ReadingList.user_id == user_uuid)
            .order_by(ReadingList.updated_at.desc().nullslast(), ReadingList.created_at.desc())
        )
    ).scalars().all()
    return [(rl, counts.get(rl.id, 0)) for rl in lists]


async def create_list(
    db: AsyncSession, user_uuid: uuid.UUID, name: str, description, is_public: bool
) -> ReadingList:
    name = _name(name)
    existing = await db.execute(
        select(ReadingList).where(ReadingList.user_id == user_uuid, ReadingList.name == name)
    )
    if existing.scalars().first():
        raise HTTPException(status_code=409, detail="A list with that name already exists")

    rl = ReadingList(
        user_id=user_uuid,
        name=name,
        description=description,
        is_public=is_public,
    )
    db.add(rl)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="A list with that name already exists")
    await db.refresh(rl)
    return rl


async def update_list(
    db: AsyncSession,
    rl: ReadingList,
    user_uuid: uuid.UUID,
    values,
) -> tuple[ReadingList, int]:
    if values.name is not None:
        name = _name(values.name)
        dup = await db.execute(
            select(ReadingList).where(
                ReadingList.user_id == user_uuid,
                ReadingList.name == name,
                ReadingList.id != rl.id,
            )
        )
        if dup.scalars().first():
            raise HTTPException(status_code=409, detail="A list with that name already exists")
        rl.name = name
    if values.description is not None:
        rl.description = values.description
    if values.is_public is not None:
        rl.is_public = values.is_public

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="A list with that name already exists")
    await db.refresh(rl)
    count = (
        await db.execute(
            select(func.count(ReadingListItem.id)).where(ReadingListItem.list_id == rl.id)
        )
    ).scalar_one()
    return rl, count


async def delete_list(db: AsyncSession, rl: ReadingList) -> None:
    await db.delete(rl)
    await db.commit()


async def hydrated_items(
    db: AsyncSession, list_uuid: uuid.UUID
) -> list[tuple[ReadingListItem, object | None]]:
    """Load items and their targets in three batched queries, not one per row."""
    items = (
        await db.execute(
            select(ReadingListItem)
            .where(ReadingListItem.list_id == list_uuid)
            .order_by(ReadingListItem.position.asc(), ReadingListItem.created_at.asc())
        )
    ).scalars().all()
    if not items:
        return []

    event_ids = [i.event_id for i in items if i.event_id]
    article_ids = [i.article_id for i in items if i.article_id]

    events: dict = {}
    if event_ids:
        rows = (await db.execute(select(Event).where(Event.id.in_(event_ids)))).scalars().all()
        events = {e.id: e for e in rows}
    articles: dict = {}
    if article_ids:
        rows = (await db.execute(select(Article).where(Article.id.in_(article_ids)))).scalars().all()
        articles = {a.id: a for a in rows}

    return [
        (item, events.get(item.event_id) if item.event_id else articles.get(item.article_id))
        for item in items
    ]


async def add_item(
    db: AsyncSession,
    list_uuid: uuid.UUID,
    event_uuid: uuid.UUID | None,
    article_uuid: uuid.UUID | None,
    note: str | None,
) -> tuple[bool, ReadingListItem]:
    """Return ``(created, item)``; an idempotent retry returns ``(False, existing)``."""
    if event_uuid:
        if not await db.get(Event, event_uuid):
            raise HTTPException(status_code=404, detail="Event not found")
        dup = await db.execute(
            select(ReadingListItem).where(
                ReadingListItem.list_id == list_uuid, ReadingListItem.event_id == event_uuid
            )
        )
    else:
        if not await db.get(Article, article_uuid):
            raise HTTPException(status_code=404, detail="Article not found")
        dup = await db.execute(
            select(ReadingListItem).where(
                ReadingListItem.list_id == list_uuid, ReadingListItem.article_id == article_uuid
            )
        )

    existing = dup.scalars().first()
    if existing:
        return False, existing

    next_pos = (
        await db.execute(
            select(func.coalesce(func.max(ReadingListItem.position), -1)).where(
                ReadingListItem.list_id == list_uuid
            )
        )
    ).scalar_one() + 1

    item = ReadingListItem(
        list_id=list_uuid,
        event_id=event_uuid,
        article_id=article_uuid,
        position=next_pos,
        note=note,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return True, item


async def remove_item(
    db: AsyncSession, list_uuid: uuid.UUID, item_uuid: uuid.UUID
) -> None:
    item = await db.get(ReadingListItem, item_uuid)
    if not item or item.list_id != list_uuid:
        raise HTTPException(status_code=404, detail="Item not found")
    await db.delete(item)
    await db.commit()


async def reorder_items(
    db: AsyncSession, list_uuid: uuid.UUID, item_uuids: list[uuid.UUID]
) -> None:
    rows = (
        await db.execute(
            select(ReadingListItem).where(
                ReadingListItem.list_id == list_uuid,
                ReadingListItem.id.in_(item_uuids),
            )
        )
    ).scalars().all()
    by_id = {r.id: r for r in rows}

    missing = [str(i) for i in item_uuids if i not in by_id]
    if missing:
        raise HTTPException(status_code=404, detail=f"Items not in list: {missing}")

    for index, item_uuid in enumerate(item_uuids):
        by_id[item_uuid].position = index
    await db.commit()
