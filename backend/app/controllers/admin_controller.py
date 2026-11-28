"""
GlobeLens AI — AdminController (ADMIN role required for all endpoints)
GET  /admin/dashboard | /admin/users | /admin/stats
PUT  /admin/users/{id}/role | /admin/users/{id}/block | /admin/articles/{id}/hide
DELETE /admin/users/{id} | /admin/comments/{id}
POST /admin/events/promote | /admin/sources

Persistence, RBAC rules, provider orchestration and Threat Lens operations live
in ``app.services.admin_service``. This controller validates input and shapes
responses.
"""
from fastapi import APIRouter, Path, status, Depends, BackgroundTasks, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field, field_validator
from typing import Optional

from app.controllers.auth_controller import get_current_user
from app.core.passwords import validate_password_strength
from app.core.rbac import require_role
from app.entities.models import User, UserRole
from app.core.database import get_db
from sqlalchemy.ext.asyncio import AsyncSession
from app.services import admin_service

# Admin-only tier. The hierarchy lives in app.core.rbac so every controller
# speaks the same role vocabulary; the name is kept for existing importers
# (e.g. newsletter_controller). require_role(ADMIN) answers anonymous callers
# with 401 and lower-ranked accounts with 403.
require_admin = require_role(UserRole.ADMIN)


# The guard lives on the router, so a moderation route added later is protected
# by default rather than by remembering to attach a dependency. The handful of
# routes below that also need the user object take it as a parameter as well.
router = APIRouter(dependencies=[Depends(require_admin)])


class UpdateRoleRequest(BaseModel):
    role: str  # GUEST | AUTH_USER | JOURNALIST | ADMIN


class CreateUserRequest(BaseModel):
    """Provision an account with an operator-chosen role."""

    name: str = Field(..., min_length=2, max_length=255)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    role: str  # GUEST | AUTH_USER | JOURNALIST | ADMIN

    @field_validator("password")
    @classmethod
    def _check_password(cls, value: str) -> str:
        return validate_password_strength(value)


class CreateSourceRequest(BaseModel):
    name: str
    url: str
    country: Optional[str] = None
    credibility_score: Optional[float] = 0.5


class PromoteEventRequest(BaseModel):
    event_id: str


class ManualBlockRequest(BaseModel):
    """Operator-issued block for an identity the model never flagged."""

    ip: str = Field(..., min_length=1, max_length=45)
    reason: Optional[str] = Field(default=None, max_length=255)


class WhitelistRequest(BaseModel):
    """Operator allow-list entry: never enforce a block on this identity."""

    ip: str = Field(..., min_length=1, max_length=45)
    note: Optional[str] = Field(default=None, max_length=255)


def _parse_uuid(raw: str, label: str):
    """Path segments are strings; a malformed id must not become a 500."""
    import uuid as _uuid

    try:
        return _uuid.UUID(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid {label} UUID")


def _validate_ip(identity: str) -> str:
    """An identity fed to the blocklist must be a real IP address."""
    import ipaddress

    try:
        return str(ipaddress.ip_address(identity.strip()))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid IP address: {identity}")


def _serialize_user(user: User) -> dict:
    return {
        "id": str(user.id),
        "name": user.name,
        "email": user.email,
        "role": user.role.value if hasattr(user.role, "value") else user.role,
        "is_blocked": user.is_blocked,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


@router.get("/dashboard", summary="Admin dashboard overview (ADMIN)")
async def get_dashboard(
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Live counts from the database, never hardcoded zeros."""
    return await admin_service.dashboard(db)


@router.get("/users", summary="List all users (ADMIN)")
async def list_users(
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    return {"users": [_serialize_user(u) for u in await admin_service.list_users(db)]}


@router.post("/users", status_code=status.HTTP_201_CREATED, summary="Create an account with any role (ADMIN)")
async def create_user(
    payload: CreateUserRequest,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Provision an account directly, bypassing public self-registration."""
    user = await admin_service.create_user(
        db,
        name=payload.name,
        email=payload.email,
        password=payload.password,
        role=payload.role,
    )
    return {"message": "Account created", "user": _serialize_user(user)}


@router.put("/users/{user_id}/role", summary="Change user role (ADMIN)")
async def update_user_role(
    user_id: str = Path(...),
    payload: UpdateRoleRequest = ...,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Persist the new role instead of echoing an unapplied escalation."""
    user, previous, role = await admin_service.update_user_role(
        db, _parse_uuid(user_id, "user"), payload.role
    )
    return {
        "message": "Role updated",
        "user_id": str(user.id),
        "previous_role": previous,
        "role": role,
    }


@router.put("/users/{user_id}/block", summary="Block / unblock a user (ADMIN)")
async def toggle_block_user(
    user_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Flip the block flag; refuse self-lockout."""
    user = await admin_service.toggle_block_user(
        db, _parse_uuid(user_id, "user"), admin.id
    )
    return {
        "message": "User block status updated",
        "user_id": str(user.id),
        "is_blocked": user.is_blocked,
    }


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete user (ADMIN)")
async def admin_delete_user(
    user_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    await admin_service.delete_user(db, _parse_uuid(user_id, "user"), admin.id)
    return None


@router.delete("/comments/{comment_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Moderate / delete comment (ADMIN)")
async def admin_delete_comment(
    comment_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    await admin_service.delete_comment(db, _parse_uuid(comment_id, "comment"))
    return None


@router.post("/events/promote", status_code=status.HTTP_200_OK, summary="Promote an event to featured (ADMIN)")
async def promote_event(
    payload: PromoteEventRequest,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    event = await admin_service.promote_event(db, _parse_uuid(payload.event_id, "event"))
    return {
        "message": "Event promoted",
        "event_id": str(event.id),
        "is_promoted": event.is_promoted,
    }


@router.put("/articles/{article_id}/hide", summary="Hide / mask article from public (ADMIN)")
async def hide_article(
    article_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    article = await admin_service.toggle_hide_article(
        db, _parse_uuid(article_id, "article")
    )
    return {
        "message": "Article visibility updated",
        "article_id": str(article.id),
        "is_hidden": article.is_hidden,
    }


@router.post("/sources", status_code=status.HTTP_201_CREATED, summary="Add a new media source (ADMIN)")
async def create_source(
    payload: CreateSourceRequest,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    source = await admin_service.create_source(
        db,
        name=payload.name,
        url=payload.url,
        country=payload.country,
        credibility_score=payload.credibility_score,
    )
    return {
        "message": "Source added",
        "id": str(source.id),
        "name": source.name,
        "url": source.url,
    }


@router.get("/stats", summary="System-wide analytics (ADMIN)")
async def get_stats(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    admin_service.require_admin_action(
        current_user, "Only administrators can access system stats"
    )
    return await admin_service.stats(db)


# ── Backend pipeline triggers ──────────────────────────────────────────────────
@router.post("/embed/process", status_code=status.HTTP_202_ACCEPTED, summary="Trigger batch article embedding process (ADMIN)")
async def process_embeddings(
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
):
    admin_service.require_admin_action(
        current_user, "Only administrators can trigger the embedding pipeline"
    )
    background_tasks.add_task(admin_service.embedding_task())
    return {"status": "embedding_batch_initiated"}


@router.post("/cluster/process", status_code=status.HTTP_202_ACCEPTED, summary="Trigger batch article clustering process (ADMIN)")
async def process_clustering(
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
):
    admin_service.require_admin_action(
        current_user, "Only administrators can trigger the clustering pipeline"
    )
    background_tasks.add_task(admin_service.clustering_task())
    return {"status": "clustering_process_initiated"}


@router.post("/llm/process", status_code=status.HTTP_202_ACCEPTED, summary="Trigger batch LLM event intelligence processing (ADMIN)")
async def process_llm(
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
):
    admin_service.require_admin_action(
        current_user, "Only administrators can trigger the LLM processing pipeline"
    )
    background_tasks.add_task(admin_service.llm_task())
    return {"status": "llm_processing_initiated"}


@router.post("/illustrate/process", status_code=status.HTTP_202_ACCEPTED, summary="Trigger batch illustration generation (ADMIN)")
async def process_illustrations(
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    limit: int | None = None,
):
    """Generate artwork for events that do not have it yet.

    The service enforces the feature flag, provider key and its own batch cap,
    so a generous ?limit cannot turn one call into an unbounded bill.
    """
    admin_service.require_admin_action(
        current_user, "Only administrators can trigger illustration generation"
    )
    task, provider = admin_service.illustration_task(limit)
    background_tasks.add_task(task, limit)
    return {"status": "illustration_processing_initiated", "provider": provider}


@router.post("/search/sync", status_code=status.HTTP_202_ACCEPTED, summary="Trigger bulk search synchronization (ADMIN)")
async def sync_search_index(
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
):
    admin_service.require_admin_action(
        current_user, "Only administrators can trigger search synchronization"
    )
    background_tasks.add_task(admin_service.search_sync_task())
    return {"status": "search_sync_initiated"}


# ─────────────────────────────────────────────────────────────────────────────
# Threat Lens (S5 sprint 1) — blocked identity ops
# ─────────────────────────────────────────────────────────────────────────────
# The worker blocks by writing a Redis marker the middleware reads on every
# request. These admin routes are the self-serve escape hatch: list what is
# blocked, issue a MANUAL block, and revoke a block without touching Redis.
# Guarded by the router-level require_admin dependency like every other route.

@router.get("/threat/blocks", summary="List Threat Lens blocks (ADMIN)")
async def list_threat_blocks(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    return await admin_service.list_threat_blocks(db, limit, offset)


@router.post("/threat/blocks", status_code=status.HTTP_201_CREATED, summary="Manually block an identity (ADMIN)")
async def manual_threat_block(payload: ManualBlockRequest):
    return await admin_service.manual_block(
        _validate_ip(payload.ip), payload.reason
    )


@router.post("/threat/blocks/{ip}/unblock", summary="Revoke a block (ADMIN)")
async def unblock_threat_ip(
    ip: str = Path(...),
    db: AsyncSession = Depends(get_db),
):
    return await admin_service.unblock(db, _validate_ip(ip))


@router.get("/threat/timeline", summary="Anomaly-score timeline (ADMIN)")
async def threat_timeline(limit: int = Query(200, ge=1, le=1000)):
    """Recent scores, oldest first; threshold comes from live settings."""
    return await admin_service.threat_timeline(limit)


@router.get("/threat/whitelist", summary="List the Threat Lens allow-list (ADMIN)")
async def list_threat_whitelist():
    return await admin_service.list_whitelist()


@router.post(
    "/threat/whitelist",
    status_code=status.HTTP_201_CREATED,
    summary="Allow-list an identity (ADMIN)",
)
async def add_threat_whitelist(payload: WhitelistRequest):
    return await admin_service.add_whitelist(
        _validate_ip(payload.ip), payload.note
    )


@router.delete("/threat/whitelist/{ip}", summary="Remove an identity from the allow-list (ADMIN)")
async def remove_threat_whitelist(ip: str = Path(...)):
    return await admin_service.remove_whitelist(_validate_ip(ip))
