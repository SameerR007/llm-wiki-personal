import json
import time

from fastapi.testclient import TestClient

from app.main import create_app

from .test_query import extract_handler


def sse(resp):
    return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]


def wait_job(client, job_id):
    for _ in range(200):
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_end_to_end_api(make_ctx):
    ctx = make_ctx({"extract": extract_handler()}, relevance_floor=0.05)
    client = TestClient(create_app(ctx))
    h = client.get("/api/health").json()
    assert h["ok"] and h["offline"] is True
    # this test covers the v1 graph-first flow; tests/test_hybrid.py covers the hybrid one
    s = client.patch("/api/settings", json={"similarity_threshold": 0.3, "auto_accept": True,
                                            "query_mode": "graph_first"}).json()
    assert s["similarity_threshold"] == 0.3 and "llm_api_key" not in s
    p = client.post("/api/sync/preview").json()
    assert len(p["new"]) == 2 and "estimated_llm_calls" in p
    job = client.post("/api/sync/run", json={"new_versions": {}}).json()
    j = wait_job(client, job["job_id"])
    assert j["status"] == "done" and "graph_ids" in j["result"]
    g = client.get("/api/graph").json()
    kinds = {n["kind"] for n in g["nodes"]}
    assert {"folder", "file", "chunk", "entity", "class"} <= kinds
    ids = {n["id"] for n in g["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in g["edges"])
    sim = client.get("/api/graph", params={"layers": "similarity"}).json()
    sim_ids = {n["id"] for n in sim["nodes"]}
    assert all(e["source"] in sim_ids and e["target"] in sim_ids for e in sim["edges"])
    files = client.get("/api/files").json()
    assert {f["path"] for f in files} == {"vendors/acme_contract.md", "notes/team.md"}

    r = client.post("/api/query", json={"question": "What does the Acme hosting contract cost per year?"})
    assert r.headers["content-type"].startswith("text/event-stream")
    evs = sse(r)
    assert evs[-1]["type"] == "done"
    ans = next(e for e in evs if e["type"] == "answer")
    assert ans["status"] == "answered"
    gid = ans["created_graph"]
    ens = client.get("/api/enrichments").json()
    assert any(e["graph_id"] == gid and e["kind"] == "query" and e["question"] for e in ens)
    diff = client.get(f"/api/enrichments/{gid}").json()
    assert {e["id"] for e in ans["used_facts"]} <= {e["id"] for e in diff["edges"]}
    full = client.get("/api/graph").json()
    assert {e["id"] for e in ans["used_facts"]} <= {e["id"] for e in full["edges"]}
    fact_edge = next(e for e in ans["used_facts"] if e["label"] == "annualCost")
    ev = client.get("/api/edge/evidence", params={"s": fact_edge["source"], "p": fact_edge["predicate"],
                                                  "o": fact_edge["target"]}).json()
    assert ev["receipts"] and ev["receipts"][0]["quote"] == "EUR 50,000 per year"
    node = client.get("/api/node", params={"iri": fact_edge["source"]}).json()
    assert node["kind"] == "entity" and node["receipts"]
    # encoded slash in graph id
    assert client.post("/api/enrichments/" + gid.replace("/", "%2F") + "/reject").json() == {"ok": True}
    assert client.post(f"/api/enrichments/{gid}/accept").json() == {"ok": True}
    assert client.get("/api/review-queue").json() == []
    q = client.post("/api/sparql", json={"query": "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }"}).json()
    assert int(q["rows"][0]["n"]["value"]) > 0
    assert client.post("/api/sparql", json={"query": "DELETE WHERE { ?s ?p ?o }"}).status_code == 400
    assert client.get("/api/graph", params={"include_questions": True}).json()["nodes"]
    pv = client.post("/api/purge/preview", json={}).json()
    assert set(pv["counts"]) == {"stale", "superseded", "removed", "orphaned", "unused", "rejected"}
    r = client.options("/api/health", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"})
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_health_reports_unconfigured_online_provider(make_ctx):
    ctx = make_ctx(llm_provider="openai", llm_model="", llm_api_key="")
    client = TestClient(create_app(ctx))
    h = client.get("/api/health").json()
    assert h["ok"] is False and any("LLM_MODEL" in p for p in h["problems"])
    evs = sse(client.post("/api/query", json={"question": "anything?"}))
    assert any(e["type"] == "error" and "not configured" in e["message"] for e in evs)
    job = client.post("/api/sync/run", json={}).json()
    j = wait_job(client, job["job_id"])
    assert j["status"] == "failed" and "LLM_MODEL" in j["message"]


def test_schema_map_endpoint(make_ctx):
    from app.graph import facts as F
    from app.graph import vocab as V
    from app.graph.store import iri, lit

    ctx = make_ctx()
    run = F.new_run_id("query")
    F.create_run(ctx.store, run, "query", "accepted")
    g = V.g_enrich(run)
    a, b = V.entity_iri("Deal"), V.entity_iri("Atlas")
    ctx.store.add_many([(a, V.RDFS_LABEL, lit("Deal"), g), (a, V.RDF_TYPE, iri(V.kg("Contract")), g),
                        (b, V.RDFS_LABEL, lit("Atlas"), g), (b, V.RDF_TYPE, iri(V.kg("Project")), g)])
    F.add_fact(ctx.store, run, a, V.kg("forProject"), iri(b))
    rows = TestClient(create_app(ctx)).get("/api/schema-map").json()["rows"]
    assert rows == [{"subject_class": V.kg("Contract"), "property": V.kg("forProject"), "object_class": V.kg("Project"),
                     "count": 1, "line": "Contract --forProject--> Project (1)"}]
