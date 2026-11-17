"""Build the configured vector store."""
from __future__ import annotations

from ..config.settings import Settings
from .local import LocalVectorStore, VectorStore


def make_vectorstore(settings: Settings, persist: bool = True) -> VectorStore:
    if settings.vector_backend != "local":
        raise ValueError(f"VECTOR_BACKEND={settings.vector_backend!r} is not supported (use local)")
    return LocalVectorStore(settings.vector_path if persist else None)
