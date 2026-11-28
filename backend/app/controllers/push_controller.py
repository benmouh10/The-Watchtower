"""
GlobeLens AI — PushController

GET    /push/vapid-public-key   public key for the browser subscription
POST   /push/subscribe          register this browser's push endpoint (auth)
DELETE /push/unsubscribe        remove a push endpoint (auth)
GET    /push/preferences        read notification opt-ins (auth)
PUT    /push/preferences        update notification opt-ins (auth)
POST   /push/test               send a test notification to the caller (auth)

All mutating routes are per-user and require authentication. A subscription is
keyed by its globally unique endpoint, so re-subscribing the same browser while
logged in as a different user reassigns it rather than duplicating.

Persistence and delivery orchestration live in ``app.services.push_service``.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.auth_controller import get_current_user
from app.core.database import get_db
from app.entities.models import User
from app.services import push_service

router = APIRouter()


# ── Schemas ────────────────────────────────────────────────────────────────────
class PushKeys(BaseModel):
    p256dh: str = Field(..., min_length=1)
    auth: str = Field(..., min_length=1)


class SubscribeBody(BaseModel):
    endpoint: str = Field(..., min_length=1)
    keys: PushKeys


class UnsubscribeBody(BaseModel):
    endpoint: str = Field(..., min_length=1)


class PreferenceOut(BaseModel):
    breaking_news: bool
    followed_events: bool
    daily_briefing: bool
    briefing_hour_utc: int
    timezone: str


class PreferenceUpdate(BaseModel):
    breaking_news: Optional[bool] = None
    followed_events: Optional[bool] = None
    daily_briefing: Optional[bool] = None
    briefing_hour_utc: Optional[int] = Field(None, ge=0, le=23)
    timezone: Optional[str] = Field(None, max_length=64)


class StatusResponse(BaseModel):
    subscribed: bool
    endpoint: str


class DeliveryResponse(BaseModel):
    sent: int
    failed: int
    pruned: int
    skipped: int


def _preference_out(pref) -> PreferenceOut:
    return PreferenceOut(
        breaking_news=pref.breaking_news,
        followed_events=pref.followed_events,
        daily_briefing=pref.daily_briefing,
        briefing_hour_utc=pref.briefing_hour_utc,
        timezone=pref.timezone,
    )


# ── Public: VAPID key ──────────────────────────────────────────────────────────
@router.get("/vapid-public-key", summary="Get the VAPID public key for push")
async def vapid_public_key():
    """Expose the application server key the browser needs to subscribe.

    `enabled` is false until keys are configured, so the client can hide or
    disable the notification controls rather than fail at subscribe time.
    """
    return {
        "public_key": push_service.settings.VAPID_PUBLIC_KEY,
        "enabled": push_service.is_configured(),
    }


# ── Auth: subscribe / unsubscribe ──────────────────────────────────────────────
@router.post(
    "/subscribe",
    response_model=StatusResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a browser push subscription",
)
async def subscribe(
    body: SubscribeBody,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await push_service.subscribe(
        db, current_user.id, body.endpoint, body.keys.p256dh, body.keys.auth
    )
    return StatusResponse(subscribed=True, endpoint=body.endpoint)


@router.delete(
    "/unsubscribe",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a browser push subscription",
)
async def unsubscribe(
    body: UnsubscribeBody,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await push_service.unsubscribe(db, current_user.id, body.endpoint)
    return None


# ── Auth: preferences ──────────────────────────────────────────────────────────
@router.get("/preferences", response_model=PreferenceOut, summary="Get push preferences")
async def get_preferences(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return _preference_out(await push_service.read_preferences(db, current_user.id))


@router.put("/preferences", response_model=PreferenceOut, summary="Update push preferences")
async def update_preferences(
    body: PreferenceUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    pref = await push_service.update_preferences(
        db, current_user.id, body.model_dump(exclude_unset=True)
    )
    return _preference_out(pref)


# ── Auth: test delivery ────────────────────────────────────────────────────────
@router.post(
    "/test",
    response_model=DeliveryResponse,
    summary="Send a test push to the caller's devices",
)
async def send_test(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await push_service.send_test(db, current_user.id)
    except push_service.PushNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        )
    return DeliveryResponse(**result)
