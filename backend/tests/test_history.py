"""Saved question views: the answer event carries question_id; GET /api/questions(/{id}) restore a question's view."""
import json
import time

from fastapi.testclient import TestClient

from app.history import QuestionHistory, cited_chunks
from app.ingest.jobs import JobManager
from app.main import create_app

from .test_hybrid import COST_Q, QUOTE, cite_passage, terms, wait_job
from .test_query import extract_handler


def sse(resp):
    return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]


def wait_learn(client, qid):
    for _ in range(500):
        rec = client.get(f"/api/questions/{qid}").json()
        if (rec.get("learn") or {}).get("state") != "running":
            return rec
        time.sleep(0.01)
    raise AssertionError("learning did not finish")


def synced_client(ctx):
    client = TestClient(create_app(ctx))
    job = client.post("/api/sync/run", json={"new_versions": {}}).json()
    wait_job(ctx, job["job_id"])
    return client


def test_answer_is_saved_with_its_learning_result(make_ctx):
    ctx = make_ctx({"compose_answer": cite_passage("50,000", "The contract costs EUR 50,000 per year.", QUOTE),
                    "extract": extract_handler()}, relevance_floor=0.05)
    client = synced_client(ctx)
    evs = sse(client.post("/api/query", json={"question": COST_Q}))
    ans = next(e for e in evs if e["type"] == "answer")
    qid = ans["question_id"]
    assert qid and ans["learn_job"]

    rec = wait_learn(client, qid)
    assert rec["question"] == COST_Q and rec["status"] == "answered"
    assert rec["answer"]["text"] == ans["text"] and rec["answer"]["sources"] == ans["sources"]
    assert rec["answer"]["used_facts"] == ans["used_facts"]
    assert [s["stage"] for s in rec["steps"]][:1] == ["record"]
    assert rec["cited_chunks"] and rec["cited_chunks"][0]["chunk"] == ans["sources"][0]["chunk"]
    learn = rec["learn"]
    assert learn["state"] == "done" and learn["created"] >= 1 and learn["edges"] and learn["nodes"]
    assert learn["graph_id"].startswith("enrich/q-")

    listed = client.get("/api/questions").json()
    assert [q["id"] for q in listed] == [qid]
    assert listed[0]["status"] == "answered" and listed[0]["new_facts"] == learn["created"]
    full = client.get("/api/questions", params={"full": True}).json()
    assert full[0]["answer"]["text"] == ans["text"]
    assert client.get("/api/questions/nope").status_code == 404


def test_text_only_answer_has_no_learning_and_history_is_ordered(make_ctx):
    ctx = make_ctx({"query_terms": terms("why"),
                    "compose_answer": cite_passage("50,000", "Because Acme provides the hosting.", QUOTE)},
                   relevance_floor=0.05)
    client = synced_client(ctx)
    ids = []
    for q in ("Why does Helios pay Acme Corp?", "Why is hosting needed?"):
        ans = next(e for e in sse(client.post("/api/query", json={"question": q})) if e["type"] == "answer")
        ids.append(ans["question_id"])
        rec = client.get(f"/api/questions/{ans['question_id']}").json()
        assert rec["learn"] is None and rec["answer"]["used_facts"] == []
    assert [q["id"] for q in client.get("/api/questions").json()] == ids
    assert [q["id"] for q in client.get("/api/questions", params={"limit": 1}).json()] == ids[-1:]
    assert client.delete("/api/questions").json() == {"deleted": 2}
    assert client.get("/api/questions").json() == []


def test_answering_never_reads_the_history(make_ctx):
    """No conversation memory: the agent gets the same prompts whether or not earlier questions are saved."""
    def payloads(ctx):
        return [json.dumps(p, sort_keys=True, default=str) for t, p in ctx.llm.log if t == "compose_answer"]

    scripts = lambda: {"query_terms": terms("why"),  # noqa: E731
                       "compose_answer": cite_passage("50,000", "Because Acme provides the hosting.", QUOTE)}
    a = make_ctx(scripts(), relevance_floor=0.05)
    ca = synced_client(a)
    sse(ca.post("/api/query", json={"question": "Why does Helios pay Acme Corp?"}))
    sse(ca.post("/api/query", json={"question": "Why does Helios pay Acme Corp?"}))
    first, second = payloads(a)
    assert first == second


def test_history_survives_a_restart_and_marks_lost_work(tmp_path):
    h = QuestionHistory(tmp_path / "questions")
    qid = h.create("Who signed it?")
    h.record_event(qid, {"type": "step", "stage": "record", "message": "Recorded"})
    h.record_event(qid, {"type": "sparql", "query": "SELECT * WHERE { ?s ?p ?o }"})
    h.record_event(qid, {"type": "answer", "status": "answered", "text": "Maria Lopez.", "learn_job": "j1",
                         "used_facts": [{"id": "e1"}],
                         "sources": [{"statement": None, "chunk": "c1", "file": "f1", "path": "a.md", "quote": "q"},
                                     {"statement": "s1", "chunk": "c2", "file": "f2", "path": "b.md", "quote": "q"}]})
    other = h.create("Still running")
    again = QuestionHistory(tmp_path / "questions")
    rec = again.get(qid)
    assert rec["answer"]["text"] == "Maria Lopez." and rec["sparql"] == ["SELECT * WHERE { ?s ?p ?o }"]
    assert rec["steps"] == [{"stage": "record", "message": "Recorded"}]
    assert rec["cited_chunks"] == [{"chunk": "c1", "file": "f1", "path": "a.md"}]
    assert rec["learn"]["state"] == "interrupted"  # the job lived in the old process
    assert again.get(other)["status"] == "interrupted"
    assert again.get("../etc/passwd") is None


def test_cited_chunks_skip_fact_receipts_and_duplicates():
    srcs = [{"statement": None, "chunk": "c1"}, {"statement": None, "chunk": "c1"}, {"statement": "s", "chunk": "c2"}]
    assert [c["chunk"] for c in cited_chunks(srcs)] == ["c1"]


def test_job_watch_runs_once_after_finish():
    jobs = JobManager()
    seen = []
    job = jobs.start(lambda progress: {"x": 1}, background=False)
    assert jobs.watch(job.id, lambda j: seen.append(j.result))
    assert seen == [{"x": 1}]
    assert jobs.watch("unknown", seen.append) is False


def test_clear_deletes_every_saved_question_and_view(tmp_path):
    h = QuestionHistory(tmp_path)
    a = h.create("first?")
    h.record_event(a, {"type": "answer", "status": "answered", "text": "x", "sources": [], "used_facts": []})
    (tmp_path / "broken.json").write_text("{not json")  # a file that failed to load
    assert h.clear() == 1
    assert list(tmp_path.glob("*.json")) == [] and h.list() == []
    h.set_learn(a, {"created": 3})  # a learning job finishing after Clear does not bring it back
    assert h.get(a) is None and list(tmp_path.glob("*.json")) == []
