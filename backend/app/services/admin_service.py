"""Persistence, RBAC rules and operator orchestration for admin endpoints.

The controller validates path/body input and shapes responses; every query,
provider call and policy decision lives here. Threat Lens helpers are reached
through the ``threat_lens`` module object so tests can patch them in place.
"""
import uuid

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.entities.models import (
    Article,
    BlockedIp,
    BlockSource,
    Comment,
    Event,
    ProcessingStatus,
    Source,
    User,
    UserRole,
)
from app.services import threat_lens as tl


def _role_of(user) -> str:
    return user.role.value if hasattr(user.role, "value") else user.role


def _parse_role(raw: str) -> UserRole:
    try:
        return UserRole(raw.upper())
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown role '{raw}'. Valid roles: "
                   f"{', '.join(r.value for r in UserRole)}",
        )


def require_admin_action(current_user: User, detail: str) -> None:
    """Pipeline triggers use get_current_user, so check the role here."""
    if _role_of(current_user) != UserRole.ADMIN.value:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


# ── Dashboard and user administration ─────────────────────────────────────────
async def dashboard(db: AsyncSession) -> dict:
    async def count(model) -> int:
        return int(
            (await db.execute(select(func.count()).select_from(model))).scalar_one()
        )

    return {
        "total_users": await count(User),
        "total_events": await count(Event),
        "total_articles": await count(Article),
        "total_comments": await count(Comment),
        "total_sources": await count(Source),
        "hidden_articles": int(
            (await db.execute(
                select(func.count()).select_from(Article).where(Article.is_hidden.is_(True))
            )).scalar_one()
        ),
        "blocked_users": int(
            (await db.execute(
                select(func.count()).select_from(User).where(User.is_blocked.is_(True))
            )).scalar_one()
        ),
    }


async def list_users(db: AsyncSession) -> list[User]:
    return list(
        (await db.execute(select(User).order_by(User.created_at.desc()))).scalars().all()
    )


async def create_user(
    db: AsyncSession, *, name: str, email: str, password: str, role: str
) -> User:
    """Provision an account with an operator-chosen role."""
    from app.services.auth_service import hash_password

    new_role = _parse_role(role)
    normalized_email = email.strip().lower()
    existing = await db.execute(select(User).where(User.email == normalized_email))
    if existing.scalars().first():
        raise HTTPException(status_code=409, detail="Email is already registered")

    user = User(
        name=name.strip(),
        email=normalized_email,
        password_hash=hash_password(password),
        role=new_role,
        is_blocked=False,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


async def update_user_role(
    db: AsyncSession, user_uuid: uuid.UUID, role: str
) -> tuple[User, str, str]:
    """Persist the new role; never echo an escalation that was not written."""
    new_role = _parse_role(role)
    user = await db.get(User, user_uuid)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    previous = _role_of(user)
    user.role = new_role
    await db.commit()
    await db.refresh(user)
    return user, previous, new_role.value


async def toggle_block_user(
    db: AsyncSession, user_uuid: uuid.UUID, admin_id
) -> User:
    """An admin cannot lock themselves (and every other admin) out."""
    if user_uuid == admin_id:
        raise HTTPException(status_code=400, detail="An admin cannot block their own account")
    user = await db.get(User, user_uuid)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.is_blocked = not user.is_blocked
    await db.commit()
    await db.refresh(user)
    return user


async def delete_user(db: AsyncSession, user_uuid: uuid.UUID, admin_id) -> None:
    if user_uuid == admin_id:
        raise HTTPException(status_code=400, detail="An admin cannot delete their own account")
    user = await db.get(User, user_uuid)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    await db.delete(user)
    await db.commit()


async def delete_comment(db: AsyncSession, comment_uuid: uuid.UUID) -> None:
    comment = await db.get(Comment, comment_uuid)
    if not comment:
        raise HTTPException(status_code=404, detail="Comment not found")
    await db.delete(comment)
    await db.commit()


async def promote_event(db: AsyncSession, event_uuid: uuid.UUID) -> Event:
    event = await db.get(Event, event_uuid)
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    event.is_promoted = True
    await db.commit()
    await db.refresh(event)
    return event


async def toggle_hide_article(db: AsyncSession, article_uuid: uuid.UUID) -> Article:
    """Persist moderation state: a hidden article must really stop being served."""
    article = await db.get(Article, article_uuid)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")
    article.is_hidden = not article.is_hidden
    await db.commit()
    await db.refresh(article)
    return article


async def create_source(
    db: AsyncSession, *, name: str, url: str, country, credibility_score
) -> Source:
    name = name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Source name cannot be empty")
    if not url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Source url must be http(s)")
    if credibility_score is not None and not 0.0 <= credibility_score <= 1.0:
        raise HTTPException(status_code=400, detail="credibility_score must be between 0 and 1")

    existing = await db.execute(select(Source).where(Source.name == name))
    if existing.scalars().first():
        raise HTTPException(status_code=409, detail=f"Source '{name}' already exists")

    source = Source(
        name=name,
        url=url,
        country=country,
        credibility_score=credibility_score,
    )
    db.add(source)
    await db.commit()
    await db.refresh(source)
    return source


# ── System-wide analytics ─────────────────────────────────────────────────────
async def stats(db: AsyncSession) -> dict:
    pipeline_order = list(ProcessingStatus)

    async def count_reaching(stage: ProcessingStatus) -> int:
        reached = pipeline_order[pipeline_order.index(stage):]
        return await db.scalar(
            select(func.count(Article.id)).where(Article.processing_status.in_(reached))
        ) or 0

    # Cumulative funnel: a PROCESSED article has also reached every earlier
    # stage, so counting only the current status would drain the funnel to zero.
    scraped = await count_reaching(ProcessingStatus.SCRAPED)
    vectorized = await count_reaching(ProcessingStatus.EMBEDDED)
    clustered = await count_reaching(ProcessingStatus.CLUSTERED)
    enriched = await db.scalar(
        select(func.count(Event.id)).where(Event.status == "PROCESSED")
    ) or 0

    media_split = {
        row[0]: row[1]
        for row in (
            await db.execute(
                select(Source.name, func.count(Article.id)).join(Article).group_by(Source.name)
            )
        ).all()
    }
    topic_dist = {
        row[0]: row[1]
        for row in (
            await db.execute(
                select(Event.topic, func.count(Event.id))
                .where(Event.topic.isnot(None))
                .group_by(Event.topic)
            )
        ).all()
    }
    bias_dist = {
        row[0].name: row[1]
        for row in (
            await db.execute(
                select(Event.bias_lean, func.count(Event.id))
                .where(Event.bias_lean.isnot(None))
                .group_by(Event.bias_lean)
            )
        ).all()
    }

    if not media_split:
        media_split = {"BBC News": 0, "CNN": 0, "Al Jazeera": 0}
    for topic in ["POLITICS", "ECONOMY", "TECHNOLOGY", "SPORTS", "HEALTH", "WORLD"]:
        topic_dist.setdefault(topic, 0)
    for bias in ["LEFT", "CENTER_LEFT", "CENTER", "CENTER_RIGHT", "RIGHT"]:
        bias_dist.setdefault(bias, 0)

    return {
        "funnel": {
            "scraped": scraped,
            "vectorized": vectorized,
            "clustered": clustered,
            "enriched": enriched,
        },
        "media_split": media_split,
        "topic_distribution": topic_dist,
        "bias_distribution": bias_dist,
    }


# ── Background pipeline orchestration ─────────────────────────────────────────
def embedding_task():
    from app.services.embedding_service import EmbeddingService

    return EmbeddingService().process_scraped_batch


def clustering_task():
    from app.services.clustering_service import ClusteringService

    return ClusteringService().cluster_unassigned_articles


def llm_task():
    from app.services.llm_service import LLMService

    return LLMService().process_pending_events


def illustration_task(limit):
    """Validate provider configuration before accepting the batch request."""
    from app.services.illustration_service import IllustrationService

    service = IllustrationService()
    if not settings.ILLUSTRATION_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Illustration generation is disabled (ILLUSTRATION_ENABLED is off)",
        )
    if not service.configured:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"No API key configured for illustration provider '{service.provider}'",
        )
    return service.process_batch, service.provider


def search_sync_task():
    from app.services.search_service import SearchService

    return SearchService().sync_all_processed_events


# ── Threat Lens operator endpoints ────────────────────────────────────────────
async def list_threat_blocks(db: AsyncSession, limit: int, offset: int) -> dict:
    """Durable rows enriched with live Redis enforcement and allow-list state."""
    rows = list(
        (
            await db.execute(
                select(BlockedIp)
                .order_by(BlockedIp.blocked_at.desc())
                .offset(offset)
                .limit(limit)
            )
        ).scalars().all()
    )

    active_flags = {}
    if rows:
        try:
            from app.services.cache_service import cache_service

            client = await cache_service._get_client()
            keys = [f"{settings.THREAT_LENS_BLOCKLIST_KEY_PREFIX}:{b.ip}" for b in rows]
            values = await client.mget(*keys)
            active_flags = {b.ip: bool(v) for b, v in zip(rows, values)}
        except Exception:
            pass  # fail-open: flags stay False rather than 500ing the admin panel

    whitelisted_ips = {entry["ip"] for entry in await tl.list_whitelist()}

    return {
        "count": len(rows),
        "blocks": [
            {
                "ip": b.ip,
                "source": b.source,
                "reason": b.reason,
                "risk_score": round(b.risk_score, 4) if b.risk_score is not None else None,
                "blocked_at": b.blocked_at.isoformat() if b.blocked_at else None,
                "expires_at": b.expires_at.isoformat() if b.expires_at else None,
                # A whitelisted identity is never enforced, even if a stale
                # marker survived the allow-list write.
                "active": active_flags.get(b.ip, False) and b.ip not in whitelisted_ips,
                "whitelisted": b.ip in whitelisted_ips,
            }
            for b in rows
        ],
        "recent_feed": await tl.recent_blocks(limit),
    }


async def manual_block(identity: str, reason: str | None) -> dict:
    """Operator-issued block, indistinguishable from a model block downstream."""
    reason = reason or "manual_block_by_admin"
    if await tl.is_whitelisted(identity):
        raise HTTPException(
            status_code=409,
            detail=f"{identity} is whitelisted; remove it from the whitelist before blocking it",
        )
    await tl.block_identity(identity, reason)
    await tl.persist_block(identity, reason, risk=1.0, source=BlockSource.MANUAL.value)
    return {
        "message": "Block issued",
        "ip": identity,
        "source": BlockSource.MANUAL.value,
        "reason": reason,
    }


async def unblock(db: AsyncSession, identity: str) -> dict:
    """Clear the Redis marker/window and the durable row."""
    row = (
        await db.execute(select(BlockedIp).where(BlockedIp.ip == identity))
    ).scalars().first()

    cleared_enforcement = await tl.unblock_identity(identity)
    cleared_record = False
    if row is not None:
        cleared_record = await tl.delete_blocked_ip(identity)

    if row is None and not cleared_enforcement:
        raise HTTPException(status_code=404, detail=f"No block found for {identity}")

    return {
        "message": "Block revoked",
        "ip": identity,
        "cleared_enforcement": cleared_enforcement,
        "cleared_record": cleared_record,
    }


async def threat_timeline(limit: int) -> dict:
    samples = await tl.recent_scores(limit)
    return {
        "count": len(samples),
        "threshold": settings.THREAT_LENS_RISK_THRESHOLD,
        "samples": samples,
    }


async def list_whitelist() -> dict:
    entries = await tl.list_whitelist()
    return {"count": len(entries), "whitelist": entries}


async def add_whitelist(identity: str, note: str | None) -> dict:
    """Trust an identity and lift any block already in force."""
    try:
        entry = await tl.add_whitelist(identity, note)
    except Exception:
        raise HTTPException(
            status_code=503, detail="Threat Lens cache unavailable; whitelist unchanged"
        )

    cleared_enforcement = await tl.unblock_identity(identity)
    cleared_record = await tl.delete_blocked_ip(identity)
    return {
        "message": "Whitelisted",
        "ip": identity,
        "added_at": entry["added_at"],
        "note": entry["note"],
        "cleared_enforcement": cleared_enforcement,
        "cleared_record": cleared_record,
    }


async def remove_whitelist(identity: str) -> dict:
    try:
        removed = await tl.remove_whitelist(identity)
    except Exception:
        raise HTTPException(
            status_code=503, detail="Threat Lens cache unavailable; whitelist unchanged"
        )
    if not removed:
        raise HTTPException(status_code=404, detail=f"{identity} is not whitelisted")
    return {"message": "Removed from whitelist", "ip": identity, "removed": True}
