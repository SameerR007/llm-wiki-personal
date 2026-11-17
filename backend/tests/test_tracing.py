"""Optional Langfuse tracing: off by default, one generation per LLM call, one trace per question / Sync."""
import json
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import tracing
from app.agent.hybrid import run_hybrid
from app.config.settings import Settings
from app.ingest.sync import run_sync
from app.llm.base import LLMError
from app.llm.openai_provider import OpenAIProvider
from app.main import create_app

from .conftest import ScriptedLLM
from .test_hybrid import COST_Q, QUOTE, cite_passage, wait_job
from .test_query import extract_handler

BACKEND = Path(__file__).resolve().parents[1]


def lf_settings(**kw):
    return Settings(langfuse_public_key=f"pk-lf-test-{uuid.uuid4().hex[:8]}", langfuse_secret_key="sk-lf-test",
                    langfuse_host="http://127.0.0.1:9", app_env="PreProd", **kw)


@pytest.fixture
def spans():
    """Tracing on, exporting to memory (nothing leaves the process). Returns a function that flushes and
    returns the finished spans."""
    pytest.importorskip("langfuse")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exp = InMemorySpanExporter()
    assert tracing.configure(lf_settings(), span_exporter=exp, tracer_provider=TracerProvider())

    def finished():
        tracing.flush()
        return list(exp.get_finished_spans())

    yield finished
    tracing.shutdown()


def attrs(span) -> dict:
    return dict(span.attributes or {})


def by_name(all_spans, name):
    out = [s for s in all_spans if s.name == name]
    assert out, f"no span {name!r} in {[s.name for s in all_spans]}"
    return out


def meta_of(a: dict) -> dict:
    """Observation metadata (the SDK stores one attribute per key)."""
    pre = "langfuse.observation.metadata."
    return {k[len(pre):]: json.loads(v) for k, v in a.items() if k.startswith(pre)}


def parent_of(span):
    return span.parent.span_id if span.parent else None


class TracedScripted(ScriptedLLM):
    """The scripted LLM, recording a generation per call like OpenAIProvider does."""

    def complete(self, messages, json_schema=None, *, task, payload):
        with tracing.observation(task, as_type="generation", model="fake") as g:
            out = super().complete(messages, json_schema, task=task, payload=payload)
            g.update(output=out)
            return out


def fake_openai(replies):
    """A stand-in OpenAI client: each call returns the next reply (a string, or an exception to raise)."""
    replies = list(replies)
    calls = []

    def create(**kw):
        calls.append(kw)
        r = replies.pop(0)
        if isinstance(r, Exception):
            raise r
        usage = SimpleNamespace(prompt_tokens=120, completion_tokens=30, total_tokens=150,
                                prompt_tokens_details=SimpleNamespace(cached_tokens=0),
                                completion_tokens_details=SimpleNamespace(reasoning_tokens=12))
        return SimpleNamespace(model="test-model-2026", usage=usage,
                               choices=[SimpleNamespace(message=SimpleNamespace(content=r))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return client, calls


def provider(replies):
    p = OpenAIProvider(base_url="http://x", api_key="k", model="test-model", reasoning_effort="high", light_effort="low")
    p._client, calls = fake_openai(replies)
    return p, calls


# ---- off -------------------------------------------------------------------------------------
def test_off_without_settings_and_nothing_is_recorded(make_ctx):
    assert tracing.configure(Settings()) is False and not tracing.enabled()
    with tracing.trace("question") as root, tracing.observation("x") as sp:
        assert not root and not sp and root.trace_id is None
        sp.update(output="ignored")
        root.trace_metadata(outcome="x")
    assert tracing.current_link() is None
    # the app works as before, and reports tracing off without any key
    ctx = make_ctx()
    client = TestClient(create_app(ctx))
    health = client.get("/api/health").json()
    settings = client.get("/api/settings").json()
    assert health["tracing"] is False and settings["tracing"] is False
    assert not any("langfuse" in k or "secret" in k for k in settings)


def test_off_does_not_import_the_package_and_missing_package_is_fine(monkeypatch):
    code = ("import sys; import app.tracing, app.agent.hybrid, app.llm.openai_provider, app.ingest.sync; "
            "print('langfuse' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
    monkeypatch.setitem(sys.modules, "langfuse", None)  # as if not installed
    assert tracing.configure(lf_settings()) is False and not tracing.enabled()
    p, _ = provider(['{"a": 1}'])
    assert p.complete([{"role": "user", "content": "hi"}], task="match", payload={}) == {"a": 1}


def test_settings_expose_only_on_off(make_ctx):
    s = lf_settings()
    pub = s.public()
    assert pub["tracing"] is True and pub["app_env"] == "PreProd"
    assert s.langfuse_secret_key not in json.dumps(pub) and s.langfuse_public_key not in json.dumps(pub)
    assert tracing.environment_name("PreProd") == "preprod" and tracing.environment_name("") == "default"
    assert tracing.environment_name("langfuse-x") == "default"


# ---- generations -----------------------------------------------------------------------------
def test_each_llm_call_is_a_generation_with_task_effort_and_usage(spans):
    p, calls = provider(['{"names": []}', 'not json', '{"status": "answered"}'])
    with tracing.trace("question"):
        p.complete([{"role": "user", "content": "q"}], task="query_terms", payload={})
        p.complete([{"role": "user", "content": "q"}], task="compose_answer", payload={})  # retried once
    got = spans()
    gens = [s for s in got if attrs(s).get("langfuse.observation.type") == "generation"]
    assert [g.name for g in gens] == ["query_terms", "compose_answer", "compose_answer"]
    root = by_name(got, "question")[0]
    assert all(g.context.trace_id == root.context.trace_id and parent_of(g) == root.context.span_id for g in gens)
    light, bad, good = (attrs(g) for g in gens)
    assert meta_of(light)["effort"] == "low" and meta_of(light)["task"] == "query_terms"
    assert meta_of(bad)["attempt"] == 1 and meta_of(good)["attempt"] == 2
    assert json.loads(light["langfuse.observation.model.parameters"])["reasoning_effort"] == "low"
    assert json.loads(good["langfuse.observation.model.parameters"])["reasoning_effort"] == "high"
    assert light["langfuse.observation.model.name"] == "test-model-2026"
    usage = json.loads(good["langfuse.observation.usage_details"])
    assert usage == {"input": 120, "output": 30, "total": 150, "output_reasoning_tokens": 12}
    assert bad["langfuse.observation.level"] == "WARNING" and "retrying" in bad["langfuse.observation.status_message"]
    assert json.loads(good["langfuse.observation.output"]) == {"status": "answered"}
    assert "q" in good["langfuse.observation.input"]
    assert calls[0]["reasoning_effort"] == "low" and calls[1]["reasoning_effort"] == "high"


def test_a_failed_llm_call_is_an_error_generation(spans):
    p, _ = provider([RuntimeError("connection reset")])
    with pytest.raises(LLMError):
        p.complete([{"role": "user", "content": "q"}], task="check_answer", payload={})
    g = by_name(spans(), "check_answer")[0]
    assert attrs(g)["langfuse.observation.level"] == "ERROR"


# ---- question trace --------------------------------------------------------------------------
def test_question_is_one_trace_with_both_sides_nested_and_learning_linked(make_ctx, spans):
    ctx = make_ctx({"compose_answer": cite_passage("50,000", "The contract costs EUR 50,000 per year.", QUOTE),
                    "extract": extract_handler()}, relevance_floor=0.05)
    run_sync(ctx)
    ctx.llm = TracedScripted(ctx.llm.scripts)
    evs = list(run_hybrid(ctx, COST_Q))
    ans = next(e for e in evs if e["type"] == "answer")
    assert ans["status"] == "answered" and ans["learn_job"]
    job = wait_job(ctx, ans["learn_job"])
    assert job.status == "done", job.log
    got = spans()

    root = by_name(got, "question")[0]
    tid, rid = root.context.trace_id, root.context.span_id
    q_spans = [s for s in got if s.context.trace_id == tid]
    names = {s.name for s in q_spans}
    assert {"understand", "graph_side", "text_side", "compose", "review", "learn",
            "query_terms", "match", "compose_answer", "check_answer", "extract"} <= names
    # the parallel sides are children of the question, not separate traces
    for side in ("graph_side", "text_side", "understand", "compose", "review", "learn"):
        s = by_name(got, side)[0]
        assert s.context.trace_id == tid and parent_of(s) == rid, side
    # LLM calls nest under their step; the learning job's extraction under `learn`
    understand = by_name(got, "understand")[0]
    assert parent_of(by_name(got, "query_terms")[0]) == understand.context.span_id
    assert parent_of(by_name(got, "extract")[0]) == by_name(got, "learn")[0].context.span_id
    assert parent_of(by_name(got, "check_answer")[0]) == by_name(got, "review")[0].context.span_id
    # only the question trace exists apart from the Sync
    assert {s.context.trace_id for s in got if s.name in names} == {tid}

    a = attrs(root)
    assert json.loads(a["langfuse.trace.metadata.outcome"]) == "answered"
    assert "outcome:answered" in a["langfuse.trace.tags"] and "preprod" in a["langfuse.trace.tags"]
    out = json.loads(a["langfuse.observation.output"])
    assert out["status"] == "answered" and "50,000" in out["text"]
    meta = meta_of(a)
    assert meta["passages_cited"] >= 1 and meta["shape"] and "total" in meta["timings"]
    text_out = json.loads(attrs(by_name(got, "text_side")[0])["langfuse.observation.output"])
    assert any(p["file"] == "vendors/acme_contract.md" for p in text_out["passages"])
    learn_out = json.loads(attrs(by_name(got, "learn")[0])["langfuse.observation.output"])
    assert learn_out["created"] >= 1 and learn_out["changes"]


def test_sync_is_one_trace_with_phase_spans(make_ctx, spans):
    ctx = make_ctx()
    run_sync(ctx)
    got = spans()
    root = by_name(got, "sync")[0]
    kids = [s for s in got if parent_of(s) == root.context.span_id]
    assert {"ingest", "similarity", "tables", "recheck"} <= {s.name for s in kids}
    assert len(by_name(got, "ingest")) == 2  # one per file
    out = json.loads(attrs(root)["langfuse.observation.output"])
    assert sorted(out["new"]) == ["notes/team.md", "vendors/acme_contract.md"]


# ---- failures in tracing are swallowed -------------------------------------------------------
class Broken:
    def start_as_current_observation(self, **kw):
        raise RuntimeError("exporter is down")

    def get_current_trace_id(self):
        raise RuntimeError("down")

    def flush(self):
        raise RuntimeError("down")

    def shutdown(self):
        raise RuntimeError("down")


class BrokenObs:
    trace_id = "t"
    id = "o"

    def update(self, **kw):
        raise RuntimeError("bad attribute")


def test_tracing_errors_never_break_a_question(make_ctx, monkeypatch):
    ctx = make_ctx({"compose_answer": cite_passage("50,000", "The contract costs EUR 50,000 per year.", QUOTE),
                    "extract": extract_handler()}, relevance_floor=0.05)
    run_sync(ctx)
    monkeypatch.setattr(tracing, "_client", Broken())
    ans = next(e for e in run_hybrid(ctx, COST_Q) if e["type"] == "answer")
    assert ans["status"] == "answered"
    assert tracing.current_link() is None
    tracing.flush()
    tracing.Obs(BrokenObs()).update(output="x")  # swallowed
    tracing.shutdown()  # swallowed, and tracing is off afterwards
    assert not tracing.enabled()


def test_an_error_inside_a_span_still_propagates(spans):
    with pytest.raises(ValueError):
        with tracing.observation("step"):
            raise ValueError("real error")
    s = by_name(spans(), "step")[0]
    assert attrs(s)["langfuse.observation.level"] == "ERROR"
