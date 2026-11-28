"""Domain call behind the AI News-Scout chat endpoint."""
from app.services.llm_service import LLMService


async def answer(query: str) -> tuple[str, str, bool]:
    """Return (reply, source, in_database) from the language model."""
    return await LLMService().answer_chatbot_question(query)
