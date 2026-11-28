"""
GlobeLens AI — EventController
GET  /events | /events/{id} | /events/trending | /events/latest
GET  /events/country/{country} | /events/topic/{topic} | /events/map
POST /events/{id}/follow

Queries, provider calls and domain rules live in ``app.services.event_service``;
this module validates path/query input and shapes the response.
"""
from typing import Optional

from fastapi import APIRouter, Path, Query, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rbac import require_role
from app.controllers.auth_controller import bearer, get_current_user, resolve_listener
from app.entities.models import User, UserRole
from app.schemas.audio import AudioUrlResponse
from app.schemas.event import (
    EventCard,
    EventCountryResponse,
    EventDetail,
    EventFeedResponse,
    EventFollowResponse,
    EventListResponse,
    EventMapResponse,
    EventTopicResponse,
    RelatedEventsResponse,
)
from app.services import event_service
from app.services.illustration_service import illustration_payload
from app.services.tts_service import tts_service  # noqa: F401  (configured on first use)


def _role_of(user) -> str:
    """Role as a plain string, for whichever caller shape reached the route."""
    return user.role.value if hasattr(user.role, "value") else user.role


router = APIRouter()


def _serialize(evt) -> dict:
    """Common event shape used by every list endpoint.

    Kept in one place so /events, /latest, /trending, /country and /topic all
    return identical fields; they previously had four separate inline copies.

    ``illustration`` is None until an image has actually been generated, which
    keeps the field honest: the frontend can tell "no artwork yet" apart from an
    artwork whose file has gone missing.
    """
    return {
        "id": str(evt.id),
        "title": evt.title,
        "summary": evt.summary or "",
        "topic": evt.topic or "WORLD",
        "country": evt.country or "Unknown",
        "latitude": evt.latitude,
        "longitude": evt.longitude,
        "importance_score": evt.importance_score,
        "source_count": len(evt.articles),
        "bias_lean": evt.bias_lean.name if evt.bias_lean else "CENTER",
        "created_at": evt.created_at.isoformat() if evt.created_at else None,
        "illustration": illustration_payload(evt.illustration),
    }


@router.get("", response_model=EventListResponse, summary="List all events (paginated)")
async def list_events(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    topic: Optional[str] = Query(None, description="Filter by topic"),
    country: Optional[str] = Query(None, description="Filter by country"),
    bias_lean: Optional[str] = Query(None, description="Filter by bias lean (LEFT, RIGHT, etc)"),
    min_score: Optional[float] = Query(None, description="Minimum importance score"),
    start_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    end_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
    db: AsyncSession = Depends(get_db),
):
    events, total = await event_service.list_events(
        db,
        page=page,
        limit=limit,
        topic=topic,
        country=country,
        bias_lean=bias_lean,
        min_score=min_score,
        start_date=start_date,
        end_date=end_date,
    )
    return {
        "events": [_serialize(evt) for evt in events],
        "page": page,
        "limit": limit,
        "total": total,
    }


@router.get("/trending", response_model=EventFeedResponse, summary="Get trending events by importance score")
async def get_trending(
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    """Real ranking by importance score, never a hardcoded empty list."""
    events = await event_service.trending(db, limit)
    return {"events": [_serialize(e) for e in events], "limit": limit}


@router.get("/latest", response_model=EventFeedResponse, summary="Get latest events ordered by creation date")
async def get_latest(
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    events = await event_service.latest(db, limit)
    return {"events": [_serialize(e) for e in events], "limit": limit}


@router.get("/map", response_model=EventMapResponse, summary="Get events with geolocation data for map view")
async def get_map_events(db: AsyncSession = Depends(get_db)):
    """Return lat/lon + metadata for the map interface."""
    return {"events": [_serialize(evt) for evt in await event_service.map_events(db)]}


@router.get("/country/{country}", response_model=EventCountryResponse, summary="Filter events by country")
async def get_events_by_country(
    country: str = Path(..., description="Country name"),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    """Case-insensitive, anchored match so "Iran" cannot match "Iranian"."""
    events = await event_service.events_by_country(db, country, limit)
    return {"country": country, "events": [_serialize(e) for e in events], "total": len(events)}


@router.get("/topic/{topic}", response_model=EventTopicResponse, summary="Filter events by topic")
async def get_events_by_topic(
    topic: str = Path(...),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    """Case-insensitive match, so /topic/World works with stored "WORLD"."""
    events = await event_service.events_by_topic(db, topic, limit)
    return {"topic": topic, "events": [_serialize(e) for e in events], "total": len(events)}


@router.get("/{event_id}", response_model=EventDetail, summary="Get a single event by ID")
async def get_event(
    event_id: str = Path(..., description="Event UUID"),
    db: AsyncSession = Depends(get_db),
):
    evt = await event_service.get_event(db, event_service._parse_uuid(event_id))

    articles_list = []
    # Enrichment only sends articles that have a body, and the LLM cites by
    # position within that filtered list. Numbering here with the same filter
    # keeps [N] pointing at the right article; an article with no content was
    # never shown to the model, so it gets no number and cannot be cited.
    citation_index = 0
    for art in evt.articles:
        has_body = bool(art.content and art.content.strip())
        if has_body:
            citation_index += 1
        articles_list.append({
            "id": str(art.id),
            "citation_index": citation_index if has_body else None,
            "title": art.title,
            "content": art.content or "",
            "url": art.url,
            "published_at": art.published_at.isoformat() if art.published_at else None,
            "source": {
                "name": art.source.name if art.source else "Unknown",
                "credibility_score": art.source.credibility_score if art.source else 0.5,
                "bias_lean": art.source.bias_lean.name if art.source and art.source.bias_lean else "CENTER",
            },
        })

    # Candidate conflicts surfaced for review. Neither side is marked correct:
    # deciding which outlet is wrong is a judgement this system does not make.
    contradictions = [
        {
            "nature": c.nature,
            "detail": c.detail,
            "claim_a": {"text": c.claim_a_text, "source": c.claim_a_source},
            "claim_b": {"text": c.claim_b_text, "source": c.claim_b_source},
        }
        for c in evt.contradictions
    ]

    return {
        "id": str(evt.id),
        "title": evt.title,
        "summary": evt.summary or "",
        "topic": evt.topic or "WORLD",
        "country": evt.country or "Unknown",
        "latitude": evt.latitude,
        "longitude": evt.longitude,
        "importance_score": evt.importance_score,
        "bias_lean": evt.bias_lean.name if evt.bias_lean else "CENTER",
        "status": evt.status,
        "created_at": evt.created_at.isoformat() if evt.created_at else None,
        "updated_at": evt.updated_at.isoformat() if evt.updated_at else None,
        "has_contradictions": len(contradictions) > 0,
        "contradictions": contradictions,
        "illustration": illustration_payload(evt.illustration),
        "articles": articles_list,
    }


@router.get("/{event_id}/audio/url", response_model=AudioUrlResponse, summary="Mint a signed playback URL for an event briefing")
async def get_event_audio_url(
    event_id: str = Path(..., description="Event UUID"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return a short-lived token a media element can load without a header."""
    minted = await event_service.mint_audio_url(
        db, event_service._parse_uuid(event_id), current_user.id, _role_of(current_user)
    )
    return {"token": minted["token"], "expires_at": minted["expires_at"]}


@router.get("/{event_id}/audio", summary="Get audio narration of an event synthesis")
async def get_event_audio(
    event_id: str = Path(..., description="Event UUID"),
    db: AsyncSession = Depends(get_db),
    sig: Optional[str] = Query(
        None, description="Signed playback token; alternative to the Authorization header"
    ),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer),
):
    """Stream the reconciled summary as MP3, never the full wire text."""
    from app.controllers.article_controller import _stream_narration
    from app.services.tts_service import event_narration_text

    event_uuid = event_service._parse_uuid(event_id)
    title, summary = await event_service.narration_source(db, event_uuid)

    await resolve_listener(f"event:{event_uuid}", sig, credentials, db)

    if not tts_service.configured:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Text-to-speech is not configured: set TTS_PROVIDER and its API key.",
        )

    return await _stream_narration(
        tts_service, event_narration_text(title, summary), title
    )


@router.get("/{event_id}/related", response_model=RelatedEventsResponse, summary="Get related events for timeline")
async def get_related_events(
    event_id: str = Path(..., description="Event UUID"),
    db: AsyncSession = Depends(get_db),
):
    related = await event_service.related_events(db, event_service._parse_uuid(event_id))
    return {
        "events": [
            {
                "id": str(r.id),
                "title": r.title,
                "topic": r.topic,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in related
        ]
    }


@router.get("/{event_id}/fact-check", summary="Run fact-check analysis on an event")
async def check_event_facts(
    event_id: str = Path(..., description="Event UUID"),
    db: AsyncSession = Depends(get_db),
    _user=Depends(require_role(UserRole.AUTH_USER)),
):
    return await event_service.analyze_facts(db, event_service._parse_uuid(event_id))


@router.post(
    "/{event_id}/follow",
    response_model=EventFollowResponse,
    summary="Follow / subscribe to an event",
)
async def follow_event(
    event_id: str = Path(..., description="Event UUID"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Idempotently subscribe the authenticated user to an event.

    The subscription itself is persisted by the service; notifications reuse the
    existing ``followed_events`` push category when an event is updated.
    """
    return await event_service.follow_event(
        db, event_service._parse_uuid(event_id), current_user.id
    )


@router.delete(
    "/{event_id}/follow",
    response_model=EventFollowResponse,
    summary="Unfollow an event",
)
async def unfollow_event(
    event_id: str = Path(..., description="Event UUID"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Remove the caller's subscription; 404 when they were not following."""
    return await event_service.unfollow_event(
        db, event_service._parse_uuid(event_id), current_user.id
    )
