"""Pydantic response models for the event reading surface.

These describe what the API promises, not what the ORM returns: controllers keep
shaping plain dictionaries and FastAPI validates/filters them against these
schemas. That makes the OpenAPI document useful and stops an accidental new
column from leaking into a public response.
"""
from typing import List, Optional

from pydantic import BaseModel, Field


class IllustrationOut(BaseModel):
    url: str
    width: Optional[int] = None
    height: Optional[int] = None
    attribution: str
    provider: Optional[str] = None
    model: Optional[str] = None


class EventCard(BaseModel):
    """The shared card shape used by every list and filter endpoint."""

    id: str
    title: str
    summary: str
    topic: str
    country: str
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    importance_score: Optional[float] = None
    source_count: int
    bias_lean: str
    created_at: Optional[str] = None
    illustration: Optional[IllustrationOut] = None


class EventListResponse(BaseModel):
    events: List[EventCard]
    page: int
    limit: int
    total: int


class EventFeedResponse(BaseModel):
    events: List[EventCard]
    limit: int


class EventMapResponse(BaseModel):
    events: List[EventCard]


class EventCountryResponse(BaseModel):
    country: str
    events: List[EventCard]
    total: int


class EventTopicResponse(BaseModel):
    topic: str
    events: List[EventCard]
    total: int


class SourceSummary(BaseModel):
    name: str
    credibility_score: float
    bias_lean: str


class ArticleCitation(BaseModel):
    id: str
    citation_index: Optional[int] = None
    title: str
    content: str
    url: Optional[str] = None
    published_at: Optional[str] = None
    source: SourceSummary


class ClaimOut(BaseModel):
    text: Optional[str] = None
    source: Optional[str] = None


class ContradictionOut(BaseModel):
    nature: str
    detail: Optional[str] = None
    claim_a: ClaimOut
    claim_b: ClaimOut


class EventDetail(BaseModel):
    id: str
    title: str
    summary: str
    topic: str
    country: str
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    importance_score: Optional[float] = None
    bias_lean: str
    status: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    has_contradictions: bool
    contradictions: List[ContradictionOut] = Field(default_factory=list)
    illustration: Optional[IllustrationOut] = None
    articles: List[ArticleCitation] = Field(default_factory=list)


class RelatedEvent(BaseModel):
    id: str
    title: str
    topic: Optional[str] = None
    created_at: Optional[str] = None


class RelatedEventsResponse(BaseModel):
    events: List[RelatedEvent]


class EventFollowResponse(BaseModel):
    """Result of a follow/unfollow call; following twice is not an error."""

    event_id: str
    following: bool
    already_following: bool = False
    created_at: Optional[str] = None
