"""Offline LLM provider: deterministic heuristics, no network, no key.

Good enough for ingest/sync/graph demos. It never invents facts: offline extraction
returns nothing, so the fallback path ends in "couldn't answer" unless facts exist.
"""
from __future__ import annotations

import re

from . import heuristics as H
from .base import LLMProvider


class OfflineProvider(LLMProvider):
    name = "offline"

    @property
    def offline(self) -> bool:
        return True

    @property
    def counts_toward_cost(self) -> bool:
        return False

    def complete(self, messages, json_schema=None, *, task, payload):
        self.calls += 1
        handler = getattr(self, f"_{task}", None)
        if handler is None:
            return {}
        return handler(payload)

    # ---- ingest ---------------------------------------------------------
    def _ingest_file(self, p):
        text = "\n\n".join(c["text"] for c in p["chunks"])
        out = {"summary": H.first_sentences(text) or p.get("path", ""), "keywords": H.keywords(text)}
        out.update(self._mentions(p))
        return out

    def _mentions(self, p):
        return {"mentions": [{"chunk": c["id"], "entities": H.mentions_for_text(c["text"])} for c in p["chunks"]]}

    def _resolve(self, p):
        index: dict[str, str] = {}
        for e in p["entities"]:
            for name in [e["label"], *e.get("aliases", [])]:
                index.setdefault(name.strip().lower(), e["iri"])
        return {"matches": [{"name": m["name"], "iri": index.get(m["name"].strip().lower())} for m in p["mentions"]]}

    # ---- query ----------------------------------------------------------
    def _query_terms(self, p):
        q = p["question"]
        names = H.capitalised_names(q, multi_word_only=False)
        type_words = [w for w in H.content_tokens(q) if not any(w in n.lower() for n in names)]
        return {"names": names, "type_words": type_words}

    def _match(self, p):
        q = p["question"].lower()
        ents = []
        for e in p["entities"]:
            labels = [e["label"], *e.get("aliases", [])]
            if any(lbl and lbl.lower() in q for lbl in labels):
                ents.append(e["iri"])
        type_words = {H.stem(w) for w in p.get("type_words", [])}
        classes = [c["iri"] for c in p["classes"] if H.stem(c["label"]) in type_words or c["label"].lower() in q]
        return {"entities": ents, "classes": classes}

    def _write_sparql(self, p):
        subjects = p.get("matched_entities") or []
        if p.get("inserted_triples"):
            subjects = sorted({t["s"] for t in p["inserted_triples"] if t["s"].startswith("http")})
        fact_props = sorted({d["p"] for d in p.get("description", []) if d.get("fact")})
        if p.get("inserted_triples"):
            fact_props = sorted({t["p"] for t in p["inserted_triples"] if t.get("fact")})
        if not subjects or not fact_props:
            return {"sparql": None, "reason": "no matching terms"}
        values = " ".join(f"<{s}>" for s in subjects)
        props = " ".join(f"<{x}>" for x in fact_props)
        q = (
            "SELECT ?entity ?property ?value WHERE {\n"
            f"  VALUES ?entity {{ {values} }}\n  VALUES ?property {{ {props} }}\n"
            "  ?entity ?property ?value .\n}"
        )
        return {"sparql": q, "reason": "facts of matched entities"}

    def _extract(self, p):
        return {"entities": [], "facts": []}

    def _recheck(self, p):
        results = []
        texts = {c["id"]: c["text"] for c in p["chunks"]}
        for prop in p["properties"]:
            hit = None
            for v in prop["values"]:
                for cid, text in texts.items():
                    if v and v.lower() in text.lower():
                        hit = {"property": prop["iri"], "stated": True, "value": v, "chunk": cid,
                               "quote": H.sentence_containing(text, v) or v}
                        break
                if hit:
                    break
            results.append(hit or {"property": prop["iri"], "stated": False})
        return {"results": results}

    def _answer(self, p):
        rows = p.get("rows") or []
        if not rows:
            return {"answers_question": False, "text": ""}
        lines = []
        for r in rows[:20]:
            lines.append(", ".join(f"{k}: {v}" for k, v in r.items() if v is not None))
        # Offline has no judgement: rows that came from a matched query count as an answer.
        return {"answers_question": True, "text": "From the graph:\n" + "\n".join(f"- {line}" for line in lines)}

    def _compose_answer(self, p):
        """Offline: state the given facts; else quote the passage sentence sharing most words with the question."""
        facts = p.get("facts") or []
        if facts:
            sents = [{"text": f["statement"].replace(" --", " ").replace("--> ", " ") + ".",
                      "evidence": [{"id": f["id"], "quote": (f.get("quotes") or [{}])[0].get("quote", "")}]}
                     for f in facts[:10]]
            return {"status": "answered", "sentences": sents}
        q = set(H.content_tokens(p.get("question", "")))
        best, best_n = None, 1
        for c in p.get("passages") or []:
            for sent in re.split(r"(?<=[.!?])\s+|\n+", c["text"]):
                n = len(q & set(H.content_tokens(sent)))
                if sent.strip() and n > best_n:
                    best, best_n = (c["id"], sent.strip()), n
        if best is None:
            return {"status": "not_found", "sentences": [], "reason": "no passage shares enough words with the question"}
        return {"status": "answered", "sentences": [{"text": best[1], "evidence": [{"id": best[0], "quote": best[1]}]}]}

    def _check_answer(self, p):
        """Offline has no judgement: accept the answer as written."""
        return {"verdicts": [{"id": i["id"], "ok": True} for i in p.get("answer") or []], "answers_question": True}

    # ---- suggestions ------------------------------------------------------
    def _suggest_questions(self, p):
        """Deterministic starters from file titles and the most mentioned names."""
        n = p.get("n") or 4
        out: list[str] = []
        ents = [e for e in p.get("entities") or [] if e.get("label")]
        files = [f for f in p.get("files") or [] if f.get("title")]
        for i in range(max(len(ents), len(files))):
            if i < len(files):
                out.append(f"What does {files[i]['title']} say?")
            if i < len(ents):
                out.append(f"What do my files say about {ents[i]['label']}?")
            if len(out) >= n:
                break
        return {"questions": out[:n]}
