"""Domain logic and persistence for AI fact-check requests."""
import json
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.entities.models import FactCheckRequest as FactCheckModel, FactCheckResult, User
from app.services.llm_service import LLMService
from app.services.scraper_service import ScraperService


def map_credibility(score: float) -> FactCheckResult:
    """Map a 0-100 credibility score to the product's standard verdict enum."""
    if score >= 70:
        return FactCheckResult.TRUE
    if score <= 40:
        return FactCheckResult.FALSE
    return FactCheckResult.UNCERTAIN


def _explanation_dict(analysis) -> dict:
    return {
        "credibility_score": analysis.credibility_score,
        "trust_risks": analysis.trust_risks,
        "independent_cross_references": analysis.independent_cross_references,
        "claims": [{"text": c.text, "status": c.status} for c in analysis.claims],
        "historical_matches": [
            {
                "title": hm.title,
                "last_active": hm.last_active,
                "match_percentage": hm.match_percentage,
            }
            for hm in analysis.historical_matches
        ],
        "summary": analysis.summary,
    }


def parse_explanation(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {"raw": raw}


async def submit(db: AsyncSession, input_text: str, user: User) -> tuple[FactCheckModel, dict]:
    scraped_content = ""
    if input_text.startswith("http://") or input_text.startswith("https://"):
        try:
            scraped_content = await ScraperService().extract_full_content(input_text)
        except Exception:
            # Fallback to direct URL prompt evaluation if scraping fails.
            pass

    text_to_analyze = (
        scraped_content
        if scraped_content and len(scraped_content.strip()) > 30
        else input_text
    )
    analysis = await LLMService().analyze_claim_credibility(text_to_analyze)
    explanation = _explanation_dict(analysis)
    result_enum = map_credibility(analysis.credibility_score)

    new_request = FactCheckModel(
        input_text_url=input_text,
        result=result_enum,
        explanation=json.dumps(explanation),
        user_id=user.id,
    )
    db.add(new_request)
    await db.commit()
    await db.refresh(new_request)
    return new_request, explanation


async def get_by_id(
    db: AsyncSession, request_uuid: uuid.UUID, user: User
) -> tuple[FactCheckModel, dict]:
    res = await db.execute(select(FactCheckModel).where(FactCheckModel.id == request_uuid))
    req = res.scalars().first()
    if not req:
        raise HTTPException(status_code=404, detail="Fact check request not found")

    if user.role != "ADMIN" and user.id != req.user_id:
        raise HTTPException(status_code=403, detail="Access denied")
    return req, parse_explanation(req.explanation)


async def list_for_user(
    db: AsyncSession, target_uuid: uuid.UUID, user: User
) -> list[tuple[FactCheckModel, dict]]:
    if user.role != "ADMIN" and user.id != target_uuid:
        raise HTTPException(status_code=403, detail="Access denied")

    query = (
        select(FactCheckModel)
        .where(FactCheckModel.user_id == target_uuid)
        .order_by(FactCheckModel.created_at.desc())
    )
    requests = (await db.execute(query)).scalars().all()
    return [(req, parse_explanation(req.explanation)) for req in requests]
