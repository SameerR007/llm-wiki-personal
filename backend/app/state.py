"""AppContext: the one object that wires settings, stores and providers together.

The API builds one from .env; tests build one with in-memory stores and a fake LLM.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .config.settings import Settings, load_settings
from .embeddings.base import EmbeddingProvider
from .embeddings.factory import make_embeddings
from .graph.ontology import seed_ontology
from .graph.store import GraphStore
from .history import QuestionHistory
from .ingest.jobs import JobManager
from .llm.base import LLMProvider
from .llm.factory import make_llm
from .vectorstore.factory import make_vectorstore
from .vectorstore.local import VectorStore


@dataclass
class AppContext:
    settings: Settings
    store: GraphStore
    vectors: VectorStore
    llm: LLMProvider
    embedder: EmbeddingProvider
    jobs: JobManager = field(default_factory=JobManager)
    # saved question views for the UI (API layer only; never read when answering)
    history: QuestionHistory = field(default_factory=lambda: QuestionHistory(None))

    @property
    def lock(self):
        return self.store.lock


def build_context(settings: Settings | None = None, *, in_memory: bool = False,
                  llm: LLMProvider | None = None, embedder: EmbeddingProvider | None = None) -> AppContext:
    settings = settings or load_settings()
    store = GraphStore(None if in_memory else settings.store_path)
    seed_ontology(store)
    return AppContext(
        settings=settings,
        store=store,
        vectors=make_vectorstore(settings, persist=not in_memory),
        llm=llm or make_llm(settings),
        embedder=embedder or make_embeddings(settings),
        history=QuestionHistory(None if in_memory else settings.questions_path),
    )
