import json
import time

from fastapi.testclient import TestClient

from app import suggestions as SG
from app.main import create_app

from .conftest import BUDGET_MD, write


def wait_job(client, job_id):
    for _ in range(300):
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def sync(client):
    job = client.post("/api/sync/run", json={"new_versions": {}}).json()
    j = wait_job(client, job["job_id"])
    assert j["status"] == "done", j
    return j


def test_health_has_folder_fields_and_no_secrets(make_ctx, kb):
    ctx = make_ctx(llm_api_key="sk-secret-should-not-leak")
    client = TestClient(create_app(ctx))
    h = client.get("/api/health").json()
    assert h["kb_dir"] == str(kb.resolve()) and h["file_count"] == 0 and h["last_sync_at"] is None
    assert "sk-secret" not in json.dumps(h)
    sync(client)
    h = client.get("/api/health").json()
    assert h["file_count"] == 2 and h["last_sync_at"]


def test_no_files_no_suggestions(make_ctx):
    client = TestClient(create_app(make_ctx()))
    s = client.get("/api/suggestions").json()
    assert s["questions"] == [] and s["source"] == "none" and s["kb_dir"]


def test_offline_suggestions_are_grounded(make_ctx):
    ctx = make_ctx()
    client = TestClient(create_app(ctx))
    sync(client)
    s = client.get("/api/suggestions").json()
    assert s["source"] == "offline" and 1 <= len(s["questions"]) <= 4
    assert any("Acme hosting contract" in q or "Team notes" in q for q in s["questions"])  # file titles
    assert SG.cache_path(ctx).exists()


def test_suggestions_cached_per_sync_and_invalidated_on_change(make_ctx, kb):
    calls = []

    def handler(p):
        calls.append(p)
        titles = sorted(f["title"] for f in p["files"])
        return {"questions": [f"What is in {t}?" for t in titles] + ["What is in " + titles[0] + "?", "  "]}

    ctx = make_ctx({"suggest_questions": handler})
    client = TestClient(create_app(ctx))
    sync(client)  # generated as part of the sync job: one call
    assert len(calls) == 1
    assert {"label", "type", "mentions"} <= set(calls[0]["entities"][0])
    s1 = client.get("/api/suggestions").json()
    assert s1["questions"] == ["What is in Acme hosting contract?", "What is in Team notes?"]  # deduped, blanks dropped
    assert len(calls) == 1  # served from the cache
    sync(client)  # nothing changed: no new call
    client.get("/api/suggestions")
    assert len(calls) == 1
    write(kb, "finance/budget.md", BUDGET_MD)
    sync(client)  # file set changed: regenerated once
    assert len(calls) == 2
    s2 = client.get("/api/suggestions").json()
    assert "What is in Budget 2026?" in s2["questions"] and s2["fingerprint"] != s1["fingerprint"]
    assert len(calls) == 2
    client.get("/api/suggestions", params={"refresh": True})
    assert len(calls) == 3


def test_suggestions_fall_back_when_llm_fails(make_ctx):
    def boom(p):
        raise RuntimeError("network down")

    ctx = make_ctx({"suggest_questions": boom})
    client = TestClient(create_app(ctx))
    sync(client)
    s = client.get("/api/suggestions").json()
    assert s["source"] == "fallback" and s["questions"]
