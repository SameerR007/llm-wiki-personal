"""Ask the question set against a running backend and score the answers.

    cd backend && .venv/bin/python eval/run_eval.py --label warm
    cd backend && .venv/bin/python eval/run_eval.py --set kinds --label after-fix

Cold run (empty graph): stop the backend, move data/ aside, start it, press Sync (or POST
/api/sync/run), then run this. Run it again for the warm pass (the graph has learned).

Each answer waits for its background learning job, so the next question sees what was learned.
Results go to eval/results/<label>.json; a summary is printed.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def ask(base: str, q: str) -> tuple[float, list[str], dict | None]:
    req = urllib.request.Request(f"{base}/api/query", data=json.dumps({"question": q}).encode(),
                                 headers={"content-type": "application/json"})
    t = time.time()
    steps, answer = [], None
    with urllib.request.urlopen(req, timeout=900) as r:
        for line in r:
            line = line.decode().strip()
            if not line.startswith("data:"):
                continue
            ev = json.loads(line[5:])
            if ev["type"] == "step":
                steps.append(f"{ev['stage']}: {ev['message']}")
            elif ev["type"] == "answer":
                answer = ev
    return time.time() - t, steps, answer


def wait_job(base: str, job_id: str, limit: float = 300) -> dict:
    end = time.time() + limit
    while time.time() < end:
        with urllib.request.urlopen(f"{base}/api/jobs/{job_id}", timeout=30) as r:
            j = json.load(r)
        if j["status"] != "running":
            return j
        time.sleep(1)
    return {"status": "timeout"}


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower().replace(" ", " ").replace(" ", " "))


def grade(case: dict, ans: dict | None) -> str:
    status = ans["status"] if ans else "none"
    expect = case["expect"]
    if expect == "not_found":
        return "pass" if status == "no_data" else f"FAIL ({status})"
    ok_status = ("answered",) if expect == "answer" else ("answered", "partial")
    if status not in ok_status:
        return f"FAIL ({status})"
    if not ans.get("sources"):
        return "FAIL (no sources)"
    text = norm(ans["text"])
    if any(norm(f) in text for f in case.get("forbid", [])):
        return "FAIL (stated an unstated value)"
    hits = [any(norm(k) in text for k in group) for group in case["keywords"]]
    return "pass" if all(hits) else ("partial" if any(hits) else "FAIL (wrong content)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--set", choices=["core", "kinds", "all"], default="all")
    ap.add_argument("--label", default=time.strftime("%Y%m%d-%H%M%S"))
    ap.add_argument("--no-wait", action="store_true", help="do not wait for background learning")
    args = ap.parse_args()

    cases = json.load(open(HERE / "questions.json"))["cases"]
    cases = [c for c in cases if args.set == "all" or c["set"] == args.set]
    results = []
    (HERE / "results").mkdir(exist_ok=True)
    progress = open(HERE / "results" / f"{args.label}.progress.txt", "w", buffering=1)  # line-buffered: live
    progress.write(f"{time.strftime('%H:%M:%S')} started: {len(cases)} questions\n")
    for n, c in enumerate(cases, 1):
        secs, steps, ans = ask(args.base, c["q"])
        learned = None
        if ans and ans.get("learn_job") and not args.no_wait:
            job = wait_job(args.base, ans["learn_job"])
            learned = (job.get("result") or {}).get("created")
        g = grade(c, ans)
        results.append({**c, "grade": g, "secs": round(secs, 1), "status": ans and ans["status"],
                        "text": ans and ans["text"], "reason": ans and ans.get("reason"),
                        "timings": ans and ans.get("timings"), "learned": learned, "steps": steps,
                        "sources": [s.get("quote") for s in (ans or {}).get("sources", [])]})
        print(f"{g:32s} {secs:5.1f}s  [{c['set']}/{c['cat']}] {c['q']}", flush=True)
        progress.write(f"{time.strftime('%H:%M:%S')} {n:2d}/{len(cases)} {g:28s} {secs:5.1f}s  {c['q']}\n")

    progress.write(f"{time.strftime('%H:%M:%S')} finished\n")
    progress.close()
    out = HERE / "results" / f"{args.label}.json"
    out.parent.mkdir(exist_ok=True)
    json.dump(results, open(out, "w"), indent=1, ensure_ascii=False)
    passed = sum(r["grade"] == "pass" for r in results)
    partial = sum(r["grade"] == "partial" for r in results)
    times = [r["secs"] for r in results]
    print(f"\n{passed}/{len(results)} pass, {partial} partial, {len(results) - passed - partial} fail "
          f"| median {statistics.median(times):.1f}s, max {max(times):.1f}s | saved {out}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
