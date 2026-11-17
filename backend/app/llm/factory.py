"""Build the configured LLM provider."""
from __future__ import annotations

from ..config.settings import Settings
from .base import LLMProvider
from .offline import OfflineProvider
from .openai_provider import OpenAIProvider


def make_llm(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "offline":
        return OfflineProvider()
    return OpenAIProvider(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
        reasoning_effort=settings.llm_reasoning_effort,
        light_effort=settings.llm_reasoning_effort_light,
    )
