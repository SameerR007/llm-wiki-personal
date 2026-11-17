"""Optional tracing to a (self-hosted) Langfuse.

Off unless LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY and LANGFUSE_HOST are all set in backend/.env. When it is
off, or the `langfuse` package is not installed, every function here is a cheap no-op and nothing is imported.

What is recorded (see README, "Tracing"):
- one trace per question (`question`) and per Sync run (`sync`), with spans for their steps;
- one generation per LLM call (`OpenAIProvider.complete`) and one embedding observation per embeddings call;
- the background learning job of a question as a child span of that question's trace.

Tracing never breaks or blocks a request: spans are exported in a background thread by the SDK, and any
error raised by the tracing code itself is logged (rate-limited) and swallowed.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import re
import threading
from typing import Any, Callable, Iterator

log = logging.getLogger("uvicorn.error")  # shown in the backend console

_client: Any = None  # langfuse.Langfuse while tracing is on
_env = "default"
_failures = 0
_fail_lock = threading.Lock()


# ---- setup ------------------------------------------------------------------------------------
def environment_name(app_env: str) -> str:
    """Langfuse environment: lowercase [a-z0-9_-], <= 40 chars, not starting with 'langfuse'."""
    env = re.sub(r"[^a-z0-9_-]+", "-", (app_env or "").strip().lower()).strip("-")[:40]
    if not env or env.startswith("langfuse"):
        return "default"
    return env


def settings_complete(settings) -> bool:
    return bool(getattr(settings, "langfuse_public_key", "").strip() and getattr(settings, "langfuse_secret_key", "").strip()
                and getattr(settings, "langfuse_host", "").strip())


def configure(settings, **client_kwargs) -> bool:
    """Turn tracing on when the Langfuse settings are complete; returns whether it is on.

    `client_kwargs` go to `langfuse.Langfuse` (tests pass an in-memory span exporter)."""
    global _client, _env
    shutdown()
    _env = environment_name(getattr(settings, "app_env", ""))
    if not settings_complete(settings):
        return False
    try:
        from langfuse import Langfuse
    except ImportError:
        log.warning("Langfuse settings are set but the 'langfuse' package is not installed: tracing is off "
                    "(uv pip install --python backend/.venv/bin/python -r backend/requirements.txt)")
        return False
    try:
        _client = Langfuse(public_key=settings.langfuse_public_key.strip(), secret_key=settings.langfuse_secret_key.strip(),
                           base_url=settings.langfuse_host.strip().rstrip("/"), environment=_env,
                           tracing_enabled=True, **client_kwargs)
        log.info("Tracing on: Langfuse at %s, environment %s", settings.langfuse_host.strip(), _env)
    except Exception as e:  # a bad setting must never stop the app
        _client = None
        log.warning("Langfuse tracing could not start (%s): tracing is off", e.__class__.__name__)
    return _client is not None


def enabled() -> bool:
    return _client is not None


def flush() -> None:
    if _client is not None:
        try:
            _client.flush()
        except Exception as e:
            _fail("flush", e)


def shutdown() -> None:
    """Flush and stop the client (FastAPI shutdown). Safe to call when tracing is off."""
    global _client
    c, _client = _client, None
    if c is not None:
        try:
            c.shutdown()
        except Exception as e:
            _fail("shutdown", e)


def _fail(what: str, e: BaseException) -> None:
    global _failures
    with _fail_lock:
        _failures += 1
        n = _failures
    if n <= 5 or n % 100 == 0:
        log.warning("tracing: %s failed (%s: %s); ignored (%d so far)", what, e.__class__.__name__, str(e)[:200], n)


# ---- observations -----------------------------------------------------------------------------
class Obs:
    """A handle on one Langfuse observation; every method is a no-op when tracing is off."""

    __slots__ = ("_o",)

    def __init__(self, o: Any = None):
        self._o = o

    def __bool__(self) -> bool:
        return self._o is not None

    @property
    def trace_id(self) -> str | None:
        return getattr(self._o, "trace_id", None)

    @property
    def id(self) -> str | None:
        return getattr(self._o, "id", None)

    def update(self, **kw) -> None:
        if self._o is None:
            return
        try:
            self._o.update(**{k: v for k, v in kw.items() if v is not None})
        except Exception as e:
            _fail("update", e)

    def trace_metadata(self, **kv) -> None:
        """Trace-level metadata (filterable in Langfuse; each value JSON-encoded, <= 200 chars)."""
        span = getattr(self._o, "_otel_span", None)
        if span is None:
            return
        try:
            for k, v in kv.items():
                span.set_attribute(f"langfuse.trace.metadata.{k}", json.dumps(v, default=str, ensure_ascii=False)[:200])
        except Exception as e:
            _fail("trace metadata", e)

    def trace_tags(self, tags: list[str]) -> None:
        span = getattr(self._o, "_otel_span", None)
        if span is None:
            return
        try:
            span.set_attribute("langfuse.trace.tags", [str(t)[:200] for t in tags])
        except Exception as e:
            _fail("trace tags", e)


NOOP = Obs()


@contextlib.contextmanager
def observation(name: str, *, as_type: str = "span", trace_context: dict | None = None, **kw) -> Iterator[Obs]:
    """A child observation of the current one (or of `trace_context`), current while the block runs.

    kw: input, output, metadata, model, model_parameters, usage_details, level, status_message."""
    c = _client
    if c is None:
        yield NOOP
        return
    try:
        cm = c.start_as_current_observation(name=name, as_type=as_type, trace_context=trace_context,
                                            **{k: v for k, v in kw.items() if v is not None})
        obs = Obs(cm.__enter__())
    except Exception as e:
        _fail(f"start {name}", e)
        yield NOOP
        return
    try:
        yield obs
    except BaseException as e:
        if not isinstance(e, GeneratorExit):
            obs.update(level="ERROR", status_message=f"{e.__class__.__name__}: {e}"[:1000])
        _exit(cm, name, (type(e), e, e.__traceback__))
        raise
    _exit(cm, name, (None, None, None))


def _exit(cm, name: str, exc_info) -> None:
    try:
        cm.__exit__(*exc_info)
    except BaseException as e:  # never replace the caller's exception or outcome
        if exc_info[1] is None or e is not exc_info[1]:
            _fail(f"end {name}", e)


@contextlib.contextmanager
def trace(name: str, *, input: Any = None, metadata: dict | None = None, tags: list[str] | tuple = (),
          as_type: str = "span") -> Iterator[Obs]:
    """A root observation: starts a new trace named `name` (tags: environment + name + `tags`)."""
    if _client is None:
        yield NOOP
        return
    with observation(name, as_type=as_type, input=input, metadata=metadata) as root:
        prop = None
        if root:
            try:
                from langfuse import propagate_attributes

                prop = propagate_attributes(trace_name=name, tags=[_env, name, *tags])
                prop.__enter__()
            except Exception as e:
                prop = None
                _fail("trace attributes", e)
        try:
            yield root
        finally:
            if prop is not None:
                try:
                    prop.__exit__(None, None, None)
                except Exception as e:
                    _fail("trace attributes", e)


def current_link() -> dict | None:
    """The current trace and observation ids ({trace_id, parent_span_id}), or None."""
    c = _client
    if c is None:
        return None
    try:
        tid, oid = c.get_current_trace_id(), c.get_current_observation_id()
    except Exception as e:
        _fail("current trace", e)
        return None
    if not tid:
        return None
    return {"trace_id": tid, **({"parent_span_id": oid} if oid else {})}


def bind(fn: Callable) -> Callable:
    """Run `fn` later (in another thread) inside a copy of the current context, so its observations nest
    under the current one. Cheap and correct whether tracing is on or off."""
    ctx = contextvars.copy_context()
    return lambda *a, **k: ctx.run(fn, *a, **k)


# ---- helpers ----------------------------------------------------------------------------------
def usage_of(resp: Any) -> dict[str, int] | None:
    """Token usage of an OpenAI response as Langfuse usage_details (input, output, total, + details)."""
    u = getattr(resp, "usage", None)
    if u is None:
        return None
    out: dict[str, int] = {}
    for src, dst in (("prompt_tokens", "input"), ("completion_tokens", "output"), ("total_tokens", "total")):
        v = getattr(u, src, None)
        if isinstance(v, int):
            out[dst] = v
    details = (("prompt_tokens_details", "cached_tokens", "input_cached_tokens"),
               ("completion_tokens_details", "reasoning_tokens", "output_reasoning_tokens"))
    for group, src, dst in details:
        v = getattr(getattr(u, group, None), src, None)
        if isinstance(v, int) and v:
            out[dst] = v
    return out or None


def preview(text: str, n: int = 300) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


__all__ = ["configure", "enabled", "flush", "shutdown", "observation", "trace", "current_link", "bind",
           "usage_of", "preview", "environment_name", "Obs", "NOOP"]
