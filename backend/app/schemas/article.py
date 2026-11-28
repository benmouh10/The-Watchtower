"""Pydantic response models for newsroom and pipeline articles."""
from typing import List, Optional

from pydantic import BaseModel

from app.schemas.event import IllustrationOut


class AuthorSummary(BaseModel):
    id: str
    name: str


class ArticleSource(BaseModel):
    id: Optional[str] = None
    name: str
    url: Optional[str] = None
    country: Optional[str] = None
    credibility_score: Optional[float] = None


class ArticleOut(BaseModel):
    id: str
    title: str
    content: Optional[str] = None
    url: Optional[str] = None
    published_at: Optional[str] = None
    created_at: Optional[str] = None
    event_id: Optional[str] = None
    is_hidden: bool
    processing_status: str
    origin: str
    publication_status: str
    author: Optional[AuthorSummary] = None
    source: Optional[ArticleSource] = None
    illustration: Optional[IllustrationOut] = None


class ArticleMessageResponse(ArticleOut):
    """An article plus a short confirmation of the editorial action."""

    message: str


class ArticleListResponse(BaseModel):
    articles: List[ArticleOut]


class ArticleFeedResponse(BaseModel):
    articles: List[ArticleOut]
    page: int
    limit: int
    total: int
