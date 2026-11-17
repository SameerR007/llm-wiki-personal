"""Shared fixtures: temp knowledge base, in-memory stores, offline embeddings, scripted fake LLM."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config.settings import Settings  # noqa: E402
from app.embeddings.offline import HashedEmbeddings  # noqa: E402
from app.llm.offline import OfflineProvider  # noqa: E402
from app.state import build_context  # noqa: E402


class ScriptedLLM(OfflineProvider):
    """Offline behaviour by default; per-task overrides (callable(payload) or a list of responses)."""

    name = "scripted"

    def __init__(self, scripts: dict | None = None):
        super().__init__()
        self.scripts = scripts or {}
        self.log: list[tuple[str, dict]] = []

    def complete(self, messages, json_schema=None, *, task, payload):
        self.log.append((task, payload))
        h = self.scripts.get(task)
        if h is None:
            return super().complete(messages, json_schema, task=task, payload=payload)
        self.calls += 1
        if callable(h):
            return h(payload)
        return h.pop(0) if len(h) > 1 else h[0]

    def tasks(self) -> list[str]:
        return [t for t, _ in self.log]


ACME_MD = """# Acme hosting contract

## Services

Acme Corp will provide cloud hosting for Project Phoenix at EUR 50,000 per year.
Signed by Maria Lopez.
"""

BUDGET_MD = """# Budget 2026

## Hosting line

Project Phoenix cloud hosting from Acme Corp is budgeted at EUR 48,000 per year.
"""

NOTES_MD = """# Team notes

## Kickoff

Priya Nair met Jonas Weber from Bluewave Logistics in Berlin.
"""


def write(kb: Path, rel: str, text: str) -> None:
    p = kb / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


@pytest.fixture
def kb(tmp_path) -> Path:
    root = tmp_path / "kb"
    write(root, "vendors/acme_contract.md", ACME_MD)
    write(root, "notes/team.md", NOTES_MD)
    return root


@pytest.fixture
def make_ctx(tmp_path, kb):
    def factory(scripts: dict | None = None, **settings):
        s = Settings(kb_dir=kb, data_dir=tmp_path / "data", llm_provider="offline", embedding_provider="offline")
        for k, v in settings.items():
            setattr(s, k, v)
        return build_context(s, in_memory=True, llm=ScriptedLLM(scripts), embedder=HashedEmbeddings())
    return factory


@pytest.fixture
def ctx(make_ctx):
    return make_ctx()
