"""
GlobeLens AI — FactCheckController
===================================
POST /fact-check | GET /fact-check/{id} | GET /fact-check/users/{id}

Domain logic, provider calls and persistence live in
``app.services.fact_check_service``.
"""
import uuid

from fastapi import APIRouter, Path, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.controllers.auth_controller import get_current_user
from app.entities.models import User
from app.services import fact_check_service

router = APIRouter()


class FactCheckRequest(BaseModel):
    input_text_url: str


def _parse_uuid(raw: str, label: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid {label} UUID format")


def _serialize(req, explanation: dict) -> dict:
    return {
        "id": str(req.id),
        "input": req.input_text_url,
        "result": req.result.value if req.result else None,
        "explanation": explanation,
        "created_at": req.created_at.isoformat() if req.created_at else None,
    }


@router.post("", status_code=status.HTTP_201_CREATED, summary="Submit text/URL for AI fact-checking")
async def submit_fact_check(
    payload: FactCheckRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    input_text = payload.input_text_url.strip()
    req, explanation = await fact_check_service.submit(db, input_text, current_user)
    return {
        "id": str(req.id),
        "status": "completed",
        "input": input_text,
        "result": req.result.value,
        "explanation": explanation,
        "created_at": req.created_at.isoformat() if req.created_at else None,
    }


@router.get("/{request_id}", summary="Get fact-check result by ID")
async def get_fact_check(
    request_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    req, explanation = await fact_check_service.get_by_id(
        db, _parse_uuid(request_id, "request"), current_user
    )
    return _serialize(req, explanation)


@router.get("/users/{user_id}", summary="Get all fact-check requests by user")
async def get_user_fact_checks(
    user_id: str = Path(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    items = await fact_check_service.list_for_user(
        db, _parse_uuid(user_id, "user"), current_user
    )
    return {"user_id": user_id, "requests": [_serialize(req, exp) for req, exp in items]}
