"""
GlobeLens AI — InsightsController

Aggregated, non-personal analytics that answer "what is the world paying
attention to right now":

    GET /insights/trends   Topics gaining coverage over a rolling window

Deliberately separate from /admin/stats, which reports pipeline health and
whole-database distributions to operators. These figures are derived from
published events only, and every response states the exact window it compared
so a client cannot present a stale comparison as current.

Queries and window arithmetic live in ``app.services.topic_trends_service``.
"""
from fastapi import APIRouter, Depends, Query

from app.controllers.auth_controller import get_current_user
from app.core.database import get_db
from app.entities.models import User
from app.services.topic_trends_service import topic_trends

router = APIRouter()


@router.get("/trends", summary="Topics gaining coverage")
async def get_topic_trends(
    window_days: int = Query(7, ge=1, le=90, description="Length of each comparison window in days"),
    limit: int = Query(6, ge=1, le=20),
    db=Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Compare how much coverage each topic received in the most recent window
    against the window immediately before it.

    A topic with no events in the previous window is reported as new rather
    than as an infinite percentage increase. Counts cover PROCESSED events
    only, so a half-ingested draft cannot be read as breaking coverage.
    """
    return await topic_trends(db, window_days, limit)
