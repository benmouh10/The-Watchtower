"""Pydantic response models for community comments."""
from typing import List, Optional

from pydantic import BaseModel


class CommentOut(BaseModel):
    id: str
    content: str
    created_at: Optional[str] = None
    event_id: Optional[str] = None
    article_id: Optional[str] = None
    user_id: str
    author: str


class EventCommentsResponse(BaseModel):
    event_id: str
    comments: List[CommentOut]
    total: int


class ArticleCommentsResponse(BaseModel):
    article_id: str
    comments: List[CommentOut]
    total: int
