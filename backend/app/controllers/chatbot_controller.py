"""
GlobeLens AI — ChatbotController
================================
POST /chatbot

Input validation stays here; the provider call lives in
``app.services.chatbot_service``.
"""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.controllers.auth_controller import get_current_user
from app.entities.models import User
from app.services import chatbot_service

router = APIRouter()


class ChatbotRequest(BaseModel):
    message: str


class ChatbotResponse(BaseModel):
    reply: str
    source: str
    in_database: bool


@router.post("", response_model=ChatbotResponse, summary="Query AI News-Scout assistant")
async def chat_query(
    payload: ChatbotRequest,
    current_user: User = Depends(get_current_user),
):
    query_str = payload.message.strip()
    if not query_str:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message cannot be empty.",
        )

    reply, source, in_database = await chatbot_service.answer(query_str)
    return ChatbotResponse(
        reply=reply,
        source=source,
        in_database=in_database,
    )
