"""Live progress of whatever is asking the backend questions (reads the questions graph).

    cd backend && .venv/bin/python eval/status.py          # last 12 questions
    cd backend && .venv/bin/python eval/status.py --all
"""
from __future__ import annotations

import argparse
import json
import urllib.request
from datetime import datetime, timezone

Q = """PREFIX kg: <http://kg.local/ontology#>
SELECT ?text ?at ?outcome WHERE { GRAPH <http://kg.local/graph/questions> {
  ?q a kg:Question ; kg:text ?text ; kg:askedAt ?at . OPTIONAL { ?q kg:outcome ?outcome } } } ORDER BY ?at"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()
    req = urllib.request.Request(f"{args.base}/api/sparql", data=json.dumps({"query": Q}).encode(),
                                 headers={"content-type": "application/json"})
    rows = json.load(urllib.request.urlopen(req, timeout=10))["rows"]
    val = lambda x: (x or {}).get("value") if isinstance(x, dict) else x
    now = datetime.now(timezone.utc)
    items = []
    for r in rows:
        at = datetime.fromisoformat(val(r["at"]).replace("Z", "+00:00"))
        items.append((at, val(r["text"]), val(r.get("outcome")) or "running…"))
    print(f"{len(items)} question(s) asked since the graph was created")
    shown = items if args.all else items[-12:]
    for i, (at, text, outcome) in enumerate(shown):
        nxt = items[items.index((at, text, outcome)) + 1][0] if (at, text, outcome) != items[-1] else None
        took = f"{(nxt - at).total_seconds():5.0f}s" if nxt else f"{(now - at).total_seconds():5.0f}s so far"
        print(f"  {at.astimezone().strftime('%H:%M:%S')}  {outcome:9s} {took}  {text[:90]}")


if __name__ == "__main__":
    main()
