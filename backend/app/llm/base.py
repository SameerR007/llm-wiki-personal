"""LLMProvider interface.

`complete(messages, json_schema, task=..., payload=...)` returns a parsed JSON object.

Remote providers use `messages` (the prompt built in app/llm/tasks.py). The offline
provider and the scripted fake used in tests ignore the prompt and use `task` and the
structured `payload` instead, so both paths share one call site.
"""
from __future__ import annotations

from abc import ABC, abstractmethod


class LLMError(RuntimeError):
    """The provider failed or returned unusable output."""


class NotConfiguredError(LLMError):
    """An online provider is selected but required settings are missing."""


class LLMProvider(ABC):
    name = "base"

    def __init__(self) -> None:
        self.calls = 0

    @abstractmethod
    def complete(
        self,
        messages: list[dict],
        json_schema: dict | None = None,
        *,
        task: str,
        payload: dict,
    ) -> dict: ...

    @property
    def model(self) -> str:
        return self.name

    @property
    def offline(self) -> bool:
        return False

    @property
    def counts_toward_cost(self) -> bool:
        """True if calls cost money (used by the Sync preview estimate)."""
        return True
