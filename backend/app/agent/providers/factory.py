"""ModelProvider factory allowing drop-in switching between Pydantic AI and raw OpenAI-compatible adapters."""
from __future__ import annotations

from app.agent.providers.base import ModelProvider
from app.agent.providers.openai_compat import OpenAICompatibleProvider
from app.agent.providers.pydantic_ai_provider import PydanticAIProvider
from app.config import settings


def get_default_provider() -> ModelProvider:
    if settings.llm_provider == "openai_compat":
        return OpenAICompatibleProvider()
    return PydanticAIProvider()
