"""Hybrid answering: graph + text in parallel, sentence-level evidence checks, background learning."""
import time

from fastapi.testclient import TestClient

from app.agent.hybrid import run_hybrid, shortest_path
from app.agent.query import NO_DATA_TEXT
from app.main import create_app
from app.graph import facts as F
from app.ingest.sync import run_sync

from .test_query import extract_handler

COST_Q = "What does the Acme hosting contract cost per year?"
QUOTE = "Acme Corp will provide cloud hosting for Project Phoenix at EUR 50,000 per year."


def events(ctx, q):
    evs = list(run_hybrid(ctx, q))
    assert evs[-1] == {"type": "done"}
    return evs


def answer_of(evs):
    return next(e for e in evs if e["type"] == "answer")


def wait_job(ctx, job_id):
    for _ in range(500):
        job = ctx.jobs.get(job_id)
        if job.status != "running":
            return job
        time.sleep(0.01)
    raise AssertionError("job did not finish")


def cite_passage(text_contains, sentence, quote, status="answered", missing=""):
    def handler(p):
        c = next((c for c in p["passages"] if text_contains in c["text"]), None)
        if c is None:
            return {"status": "not_found", "sentences": [], "reason": "not in passages"}
        return {"status": status, "missing": missing,
                "sentences": [{"text": sentence, "evidence": [{"id": c["id"], "quote": quote}]}]}
    return handler


def terms(shape="fact", needs_links=False, names=("Acme Corp",)):
    return lambda p: {"names": list(names), "type_words": [], "list_question": shape == "list",
                      "shape": shape, "needs_links": needs_links}


def test_answer_from_text_then_learn_in_background(make_ctx):
    ctx = make_ctx({"compose_answer": cite_passage("50,000", "The contract costs EUR 50,000 per year.", QUOTE),
                    "extract": extract_handler()}, relevance_floor=0.05)
    run_sync(ctx)
    evs = events(ctx, COST_Q)
    ans = answer_of(evs)
    assert ans["status"] == "answered" and "50,000" in ans["text"]
    assert ans["sources"] and ans["sources"][0]["quote"] == QUOTE and ans["sources"][0]["path"] == "vendors/acme_contract.md"
    assert set(ans["timings"]) >= {"understand", "graph", "text", "compose", "total"}
    # facts are learned after the answer, in a job
    assert ans["learn_job"]
    job = wait_job(ctx, ans["learn_job"])
    assert job.status == "done", job.log
    assert job.result["created"] >= 1 and job.result["graph_id"].startswith("enrich/q-")
    assert any("annualCost" in line for line in job.result["changes"])
    assert any(f.p.endswith("#annualCost") for f in F.all_facts(ctx.store))


def test_second_question_uses_the_learned_facts(make_ctx):
    seen = []

    def compose(p):
        seen.append(p)
        f = next((f for f in p["facts"] if "annualCost" in f["statement"]), None)
        if f:
            return {"status": "answered", "sentences": [{"text": "It costs EUR 50,000 per year.",
                                                         "evidence": [{"id": f["id"], "quote": ""}]}]}
        return cite_passage("50,000", "It costs EUR 50,000 per year.", QUOTE)(p)

    ctx = make_ctx({"compose_answer": compose, "extract": extract_handler(),
                    "match": lambda p: {"entities": [e["iri"] for e in p["entities"]
                                                     if e["label"] == "Acme hosting contract"], "classes": []}},
                   relevance_floor=0.05)
    run_sync(ctx)
    wait_job(ctx, answer_of(events(ctx, COST_Q))["learn_job"])
    ans = answer_of(events(ctx, COST_Q))
    assert ans["status"] == "answered"
    assert ans["used_facts"] and ans["used_facts"][0]["label"] == "annualCost"
    assert any("EUR 50,000 per year" == s["quote"] for s in ans["sources"])  # the fact's own receipt


def test_partial_answer_says_what_is_missing(make_ctx):
    ctx = make_ctx({"compose_answer": cite_passage("50,000", "The contract costs EUR 50,000 per year.", QUOTE,
                                                   status="partial", missing="the total over the whole term")},
                   relevance_floor=0.05)
    run_sync(ctx)
    ans = answer_of(events(ctx, "What does the contract cost in total?"))
    assert ans["status"] == "partial" and "Not stated in your files: the total over the whole term" in ans["text"]
    assert ans["missing"] == "the total over the whole term"


def test_why_questions_are_not_turned_into_facts(make_ctx):
    ctx = make_ctx({"query_terms": terms("why"),
                    "compose_answer": cite_passage("50,000", "Because Acme provides the hosting.", QUOTE),
                    "extract": extract_handler()}, relevance_floor=0.05)
    run_sync(ctx)
    ans = answer_of(events(ctx, "Why does Helios pay Acme Corp?"))
    assert ans["status"] == "answered" and ans["learn_job"] is None
    assert "extract" not in ctx.llm.tasks()


def test_nothing_close_enough_is_not_found(make_ctx):
    ctx = make_ctx({}, relevance_floor=0.99)
    run_sync(ctx)
    ans = answer_of(events(ctx, "What is the capital of Mars?"))
    assert ans["status"] == "no_data" and ans["text"] == NO_DATA_TEXT
    assert "compose_answer" not in ctx.llm.tasks()


def test_shortest_path_any_length(make_ctx):
    ctx = make_ctx({"extract": extract_handler()}, relevance_floor=0.05)
    run_sync(ctx)
    store = ctx.store
    ents = {e["label"]: e["iri"] for e in F.live_entities(store)}
    a, b, c, d = (F.new_entity_iri(store, x) for x in ("Ann", "Bob", "Cid", "Dee"))
    run = F.new_run_id("query")
    F.create_run(store, run, "query", "accepted")
    from app.graph import vocab as V
    import pyoxigraph as ox
    for s, o in ((a, b), (b, c), (c, d)):
        for x in (s, o):
            store.add(x, V.RDFS_LABEL, ox.Literal(x.rsplit("/", 1)[-1]), V.g_enrich(run))
        F.add_fact(store, run, s, V.kg("knows"), ox.NamedNode(o), V.LIVE)
    chain = shortest_path(store, a, d)
    assert [(f.s, f.o.value) for f in chain] == [(a, b), (b, c), (c, d)]
    assert shortest_path(store, a, d, max_len=2) == []
    assert ents  # sample entities exist alongside


def test_api_uses_hybrid_by_default(make_ctx):
    ctx = make_ctx({"compose_answer": cite_passage("50,000", "The contract costs EUR 50,000 per year.", QUOTE),
                    "extract": extract_handler()}, relevance_floor=0.05)
    client = TestClient(create_app(ctx))
    job = client.post("/api/sync/run", json={"new_versions": {}}).json()
    wait_job(ctx, job["job_id"])
    r = client.post("/api/query", json={"question": COST_Q})
    import json
    evs = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
    ans = next(e for e in evs if e["type"] == "answer")
    assert ans["status"] == "answered" and ans["learn_job"]
    wait_job(ctx, ans["learn_job"])
    j = client.get(f"/api/jobs/{ans['learn_job']}").json()
    assert j["status"] == "done" and j["result"]["graph_id"]


BUDGET_CSV = "Project,Vendor,Item,Annual cost (EUR)\nProject Phoenix,Acme Corp,Cloud hosting,48000\nProject Phoenix,Acme Corp,Kubernetes training,6000\n"


def test_sync_loads_spreadsheet_rows(make_ctx, kb):
    from .conftest import write

    write(kb, "finance/budget.csv", BUDGET_CSV)
    seen = []

    def extract(p):
        seen.append(p)
        rows = [c for c in p["chunks"] if "Kubernetes training" in c["text"]]
        if not rows:
            return {"answerable": False, "entities": [], "facts": [], "reason": "no table"}
        cid, text = rows[0]["id"], rows[0]["text"]
        line = next(x for x in text.splitlines() if "Kubernetes training" in x)
        ph = next((e["iri"] for e in p["entities_in_chunks"] if e["label"] == "Project Phoenix"), None)
        ents = [{"key": "r", "label": "Kubernetes training", "class": {"choice": "new", "label": "BudgetLine",
                                                                      "description": "A budget row"}}]
        facts = [{"subject": "r", "property": {"name": "annualCost", "kind": "datatype"},
                  "object": {"value": "6000", "datatype": "xsd:decimal"}, "receipts": [{"chunk": cid, "quote": line}]}]
        if ph:
            ents.append({"key": "p", "label": "Project Phoenix", "existing": ph})
            facts.append({"subject": "r", "property": {"name": "forProject", "kind": "object"},
                          "object": {"entity": "p"}, "receipts": [{"chunk": cid, "quote": line}]})
        return {"answerable": True, "entities": ents, "facts": facts}

    ctx = make_ctx({"extract": extract})
    from app.ingest.sync import preview
    assert preview(ctx)["estimated_llm_calls"] >= 0
    res = run_sync(ctx)
    assert seen and "Record every data row" in seen[0]["question"]
    assert res["table_rows"] >= 1 and any(g.startswith("enrich/sync-") for g in res["graph_ids"])
    assert any("annualCost" in line for line in res["changes"]), res["changes"]
    assert any(f.p.endswith("#annualCost") and f.o.value == "6000" for f in F.all_facts(ctx.store))



def review(ok=True, answers=True):
    return lambda p: {"verdicts": [{"id": i["id"], "ok": ok if callable(ok) is False else ok(i)} for i in p["answer"]],
                      "answers_question": answers, "why": "test"}


def test_review_removes_claims_the_source_does_not_state(make_ctx):
    ctx = make_ctx({"compose_answer": cite_passage("50,000", "Acme raised the price because of demand.", QUOTE),
                    "check_answer": review(ok=False)}, relevance_floor=0.05)
    run_sync(ctx)
    evs = events(ctx, "Why did Acme raise the price?")
    assert answer_of(evs)["status"] == "no_data"
    assert any("Review removed 1" in e.get("message", "") for e in evs)


def test_true_but_off_topic_answer_is_not_shown(make_ctx):
    ctx = make_ctx({"compose_answer": cite_passage("50,000", "Acme provides cloud hosting for Project Phoenix.", QUOTE),
                    "check_answer": review(ok=True, answers=False)}, relevance_floor=0.05)
    run_sync(ctx)
    ans = answer_of(events(ctx, "What does Deloitte charge us?"))
    assert ans["status"] == "no_data" and ans["reason"] == "test"


def _three_kinds(p):
    c = next(c for c in p["passages"] if "50,000" in c["text"])
    return {"status": "answered", "sentences": [
        {"kind": "claim", "text": "Hosting costs EUR 50,000 per year.", "evidence": [{"id": c["id"], "quote": QUOTE}]},
        {"kind": "calculation", "text": "Over the three-year term that is 3 x EUR 50,000 = EUR 150,000.",
         "evidence": [{"id": c["id"], "quote": QUOTE}]},
        {"kind": "explanation", "text": "So the contract is the main hosting cost.", "evidence": []},
        {"kind": "claim", "text": "An uncited claim.", "evidence": []},
    ]}


def test_calculations_and_explanations_are_allowed(make_ctx):
    seen = []

    def check(p):
        seen.append(p)
        return {"verdicts": [{"id": i["id"], "ok": True} for i in p["answer"]], "answers_question": True}

    ctx = make_ctx({"compose_answer": _three_kinds, "check_answer": check}, relevance_floor=0.05)
    run_sync(ctx)
    evs = events(ctx, "What does the Acme contract cost over its term?")
    ans = answer_of(evs)
    assert ans["status"] == "answered"
    assert "= EUR 150,000" in ans["text"] and "main hosting cost" in ans["text"]
    assert "An uncited claim" not in ans["text"]  # a claim must cite evidence
    kinds = {i["kind"] for i in seen[0]["answer"]}
    assert kinds == {"claim", "calculation", "explanation"}
    expl = next(i for i in seen[0]["answer"] if i["kind"] == "explanation")
    assert expl["evidence"] and "50,000" in expl["evidence"][0]  # explanations are reviewed against the answer's evidence


def test_explanation_alone_is_not_an_answer(make_ctx):
    def compose(p):
        return {"status": "answered", "sentences": [{"kind": "explanation", "text": "It depends.", "evidence": []}]}

    ctx = make_ctx({"compose_answer": compose}, relevance_floor=0.05)
    run_sync(ctx)
    assert answer_of(events(ctx, COST_Q))["status"] == "no_data"


# ---- latency and locking (a slow background job or a running sync must not wreck the next answer) ----

def test_learning_extracts_without_holding_the_store_lock(make_ctx):
    import threading
    held = []

    def extract(p):  # runs in the learning job: the store lock must be free while the model works
        got = []

        def try_lock():
            ok = ctx.lock.acquire(timeout=1)
            got.append(ok)
            if ok:
                ctx.lock.release()

        t = threading.Thread(target=try_lock)
        t.start()
        t.join()
        held.append(not got[0])
        return extract_handler()(p)

    ctx = make_ctx({"compose_answer": cite_passage("50,000", "The contract costs EUR 50,000 per year.", QUOTE),
                    "extract": extract}, relevance_floor=0.05)
    run_sync(ctx)
    ans = answer_of(events(ctx, COST_Q))
    job = wait_job(ctx, ans["learn_job"])
    assert job.status == "done", job.log
    assert held == [False]  # another thread could take the lock during the extraction call
    assert job.result["created"] >= 1  # and the facts were still stored


def test_question_waits_for_a_running_sync(make_ctx):
    import threading
    ctx = make_ctx({"compose_answer": cite_passage("50,000", "The contract costs EUR 50,000 per year.", QUOTE)},
                   relevance_floor=0.05)
    started = threading.Event()
    release = threading.Event()

    def sync_holding_lock():
        with ctx.lock:
            started.set()
            release.wait(5)
            run_sync(ctx)

    th = threading.Thread(target=sync_holding_lock)
    th.start()
    started.wait(5)
    threading.Timer(0.2, release.set).start()
    evs = events(ctx, COST_Q)  # asked while the sync is running: must see the synced files
    th.join()
    assert any("Waiting for a running sync" in e.get("message", "") for e in evs)
    assert answer_of(evs)["status"] == "answered"


def test_failed_route_planning_still_answers_from_the_text(make_ctx):
    from app.llm.base import LLMError

    def boom(p):
        raise LLMError("LLM call failed (write_sparql): timed out")

    def match(p):
        return {"entities": [e["iri"] for e in p["entities"] if e["label"] == "Acme Corp"], "classes": []}

    ctx = make_ctx({"compose_answer": cite_passage("50,000", "The contract costs EUR 50,000 per year.", QUOTE),
                    "query_terms": terms(), "match": match, "write_sparql": boom}, relevance_floor=0.05)
    run_sync(ctx)
    evs = events(ctx, COST_Q)
    assert any("route planning failed" in e.get("message", "") for e in evs)
    assert answer_of(evs)["status"] == "answered"


def test_answer_steps_have_short_timeouts():
    from app.llm.openai_provider import OpenAIProvider
    p = OpenAIProvider("http://x", "k", "m", timeout=180)
    assert p.timeout_for("match") <= 15 and p.timeout_for("check_answer") <= 60
    assert p.timeout_for("extract") == 180 and p.timeout_for("ingest_file") == 180


def test_passages_carry_their_file_summary_to_compose_and_review(make_ctx):
    seen = {}

    def compose(p):
        seen["compose"] = p
        return cite_passage("50,000", "The contract costs EUR 50,000 per year.", QUOTE)(p)

    def check(p):
        seen["check"] = p
        return {"verdicts": [{"id": i["id"], "ok": True} for i in p["answer"]], "answers_question": True}

    ctx = make_ctx({"compose_answer": compose, "check_answer": check}, relevance_floor=0.05)
    run_sync(ctx)
    assert answer_of(events(ctx, COST_Q))["status"] == "answered"
    assert all("file_summary" in c for c in seen["compose"]["passages"])
    assert any(c["file_summary"] for c in seen["compose"]["passages"])
    assert "(file summary: " in seen["check"]["answer"][0]["evidence"][0]


def test_review_of_a_fact_sees_the_whole_source_passage(make_ctx):
    from .helpers import seed_fact
    seen = {}

    def compose(p):
        f = next(f for f in p["facts"] if "annualCost" in f["statement"])
        return {"status": "answered", "sentences": [{"text": "It costs EUR 50,000 per year.",
                                                     "evidence": [{"id": f["id"], "quote": ""}]}]}

    def check(p):
        seen["check"] = p
        return {"verdicts": [{"id": i["id"], "ok": True} for i in p["answer"]], "answers_question": True}

    def match(p):
        return {"entities": [e["iri"] for e in p["entities"] if e["label"] == "Acme Corp"], "classes": []}

    ctx = make_ctx({"compose_answer": compose, "check_answer": check, "query_terms": terms(), "match": match},
                   relevance_floor=0.05)
    run_sync(ctx)
    seed_fact(ctx, "Acme Corp", "50000", "vendors/acme_contract.md", "EUR 50,000 per year")
    assert answer_of(events(ctx, COST_Q))["status"] == "answered"
    ev = seen["check"]["answer"][0]["evidence"]
    assert any(e.startswith("Quote for that fact: EUR 50,000 per year") for e in ev)
    assert any(e.startswith("Passage from vendors/acme_contract.md") and "Signed by Maria Lopez" in e for e in ev)


def test_not_found_carries_the_evidence_the_reason_is_based_on(make_ctx):
    ctx = make_ctx({"compose_answer": cite_passage("50,000", "Acme provides cloud hosting for Project Phoenix.", QUOTE),
                    "check_answer": review(ok=True, answers=False)}, relevance_floor=0.05)
    run_sync(ctx)
    ans = answer_of(events(ctx, "What does Deloitte charge us?"))
    assert ans["status"] == "no_data"
    why = ans["why_evidence"]
    assert why["facts"] == [] and len(why["chunks"]) == 1
    assert why["chunks"][0]["path"] == "vendors/acme_contract.md" and "/chunk/" in why["chunks"][0]["chunk"]


def test_not_found_without_any_evidence_has_no_why_evidence(make_ctx):
    ctx = make_ctx({}, relevance_floor=0.99)
    run_sync(ctx)
    assert "why_evidence" not in answer_of(events(ctx, "What is the capital of Mars?"))
