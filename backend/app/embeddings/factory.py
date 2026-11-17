"""Build the configured embedding provider."""
from __future__ import annotations

from ..config.settings import Settings
from .base import EmbeddingProvider
from .offline import HashedEmbeddings
from .openai_embeddings import OpenAIEmbeddings


def make_embeddings(settings: Settings) -> EmbeddingProvider:
    if settings.embedding_provider == "offline":
        return HashedEmbeddings()
    return OpenAIEmbeddings(
        base_url=settings.embedding_base_url,
        api_key=settings.embedding_api_key or settings.llm_api_key,
        model=settings.embedding_model,
    )
