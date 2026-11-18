"""OpenAI-compatible chat-completions provider (any base URL)."""
from __future__ import annotations

import json
import logging
import re
import threading
import time

from .. import tracing
from .base import LLMError, LLMProvider, NotConfiguredError

log = logging.getLogger("uvicorn.error")  # shown in the backend console
_sdk_log = logging.getLogger("openai._base_client")  # "Retrying request to /chat/completions ..." (no secrets)
if not _sdk_log.handlers:
    _sdk_log.addHandler(logging.StreamHandler())
    _sdk_log.setLevel(logging.INFO)

_retries = threading.local()  # SDK retries seen by the current thread's call (for the trace)


class _CountRetries(logging.Filter):
    def filter(self, record):
        if record.getMessage().startswith("Retrying request"):
            _retries.n = getattr(_retries, "n", 0) + 1
        return True


if not any(isinstance(f, _CountRetries) for f in _sdk_log.filters):
    _sdk_log.addFilter(_CountRetries())


class OpenAIProvider(LLMProvider):
    name = "openai"

    # Simple, short-answer steps; they run with the lighter effort when one is set.
    LIGHT_TASKS = frozenset({"query_terms", "match", "resolve", "resolve_properties", "resolve_classes",
                             "suggest_questions"})
    # Steps a person waits for while asking a question. A call that hangs is cut off after this many
    # seconds and retried once (by the SDK), instead of blocking the answer for the full default timeout.
    ANSWER_TASKS = frozenset({"write_sparql", "explore_route", "compose_answer", "check_answer", "answer"})
    LIGHT_TIMEOUT = 15.0  # these normally take 1-3 s
    ANSWER_TIMEOUT = 60.0  # these normally take 2-30 s

    def timeout_for(self, task: str) -> float:
        if task in self.LIGHT_TASKS:
            return min(self.LIGHT_TIMEOUT, self.timeout)
        if task in self.ANSWER_TASKS:
            return min(self.ANSWER_TIMEOUT, self.timeout)
        return self.timeout  # ingest / extraction (background work) keeps the long timeout

    def __init__(self, base_url: str, api_key: str, model: str, reasoning_effort: str = "", timeout: float = 180,
                 light_effort: str = ""):
        super().__init__()
        self.light_effort = (light_effort or "").strip()
        self.base_url = base_url
        self.api_key = api_key
        self._model = model
        self.reasoning_effort = (reasoning_effort or "").strip()
        self.timeout = timeout
        self._client = None

    @property
    def model(self) -> str:
        return self._model

    def _problems(self) -> list[str]:
        out = []
        if not self._model:
            out.append("LLM_MODEL is empty")
        if not self.api_key:
            out.append("LLM_API_KEY is empty")
        if not self.base_url:
            out.append("LLM_BASE_URL is empty")
        return out

    def client(self):
        problems = self._problems()
        if problems:
            raise NotConfiguredError(
                "LLM_PROVIDER=openai is selected but not configured: "
                + ", ".join(problems)
                + ". Fill these in backend/.env (or set LLM_PROVIDER=offline) and restart."
            )
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(base_url=self.base_url, api_key=self.api_key, timeout=self.timeout, max_retries=1)
        return self._client

    def complete(self, messages, json_schema=None, *, task, payload):
        client = self.client()
        msgs = list(messages)
        if json_schema:
            msgs.append(
                {
                    "role": "system",
                    "content": "Reply with ONE JSON object only, matching this JSON schema:\n"
                    + json.dumps(json_schema),
                }
            )
        kwargs = {"model": self._model, "messages": msgs, "response_format": {"type": "json_object"},
                  "timeout": self.timeout_for(task)}
        effort = self.light_effort if (task in self.LIGHT_TASKS and self.light_effort) else self.reasoning_effort
        if effort:
            kwargs["reasoning_effort"] = effort
        last_err: Exception | None = None
        params = {"reasoning_effort": effort or "-", "timeout_s": kwargs["timeout"], "response_format": "json_object"}
        for attempt in range(2):
            self.calls += 1
            t = time.time()
            _retries.n = 0
            # one Langfuse generation per model call (no-op when tracing is off)
            with tracing.observation(task, as_type="generation", model=self._model, model_parameters=params,
                                     input=msgs, metadata={"task": task, "effort": effort or "-",
                                                           "attempt": attempt + 1}) as gen:
                try:
                    resp = client.chat.completions.create(**kwargs)
                except Exception as e:  # network / API errors
                    secs = time.time() - t
                    log.warning("llm %s failed after %.1fs: %s", task, secs, e.__class__.__name__)
                    gen.update(level="ERROR", status_message=f"{e.__class__.__name__}: {str(e)[:500]}",
                               metadata={"task": task, "effort": effort or "-", "attempt": attempt + 1,
                                         "secs": round(secs, 2), "sdk_retries": getattr(_retries, "n", 0)})
                    raise LLMError(f"LLM call failed ({task}): {e}") from e
                secs = time.time() - t
                log.info("llm %s %.1fs (effort %s)", task, secs, effort or "-")
                text = (resp.choices[0].message.content or "").strip()
                meta = {"task": task, "effort": effort or "-", "attempt": attempt + 1, "secs": round(secs, 2),
                        "sdk_retries": getattr(_retries, "n", 0)}
                try:
                    out = parse_json(text)
                except ValueError as e:
                    last_err = e
                    gen.update(output=text, usage_details=tracing.usage_of(resp), metadata=meta,
                               model=getattr(resp, "model", None) or None, level="WARNING",
                               status_message=f"invalid JSON ({e}); " + ("retrying" if attempt == 0 else "giving up"))
                    continue
                gen.update(output=out, usage_details=tracing.usage_of(resp), metadata=meta,
                           model=getattr(resp, "model", None) or None)
                return out
        raise LLMError(f"LLM returned invalid JSON for {task}: {last_err}")


def parse_json(text: str) -> dict:
    try:
        out = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise ValueError("no JSON object found")
        try:
            out = json.loads(m.group(0))
        except json.JSONDecodeError as e:
            raise ValueError(str(e)) from e
    if not isinstance(out, dict):
        raise ValueError("JSON is not an object")
    return out
