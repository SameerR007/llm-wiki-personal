"""Deterministic text heuristics used by the offline provider and structured-file ingest."""
from __future__ import annotations

import re
from collections import Counter

STOPWORDS = set(
    """a an and are as at be been but by can could did do does for from had has have he her his how i if in
    into is it its me my no not of on or our she so that the their them then there these they this to us
    was we were what when where which who whom why will with would you your about after all also any
    before between both each few more most other over same some such than too very just only own while
    during until up down out off again further once here per via vs given using used use page""".split()
)

ORG_SUFFIXES = (
    "corp", "corporation", "inc", "gmbh", "ltd", "llc", "ag", "co", "plc", "sa", "group",
    "solutions", "systems", "labs", "technologies", "partners", "consulting", "logistics",
    "networks", "software", "services", "bank", "university",
)
TECH_WORDS = {
    "aws", "azure", "kubernetes", "docker", "postgres", "postgresql", "python", "react", "linux",
    "gcp", "terraform", "kafka", "redis", "openai", "sap", "salesforce", "snowflake", "jira",
}
LOCATION_WORDS = {
    "berlin", "munich", "london", "paris", "hamburg", "new york", "frankfurt", "vienna",
    "zurich", "amsterdam", "madrid", "lisbon", "dublin", "germany", "france", "spain",
}
LEADING_SKIP = {
    "the", "a", "an", "this", "that", "these", "those", "our", "we", "it", "in", "on", "at",
    "for", "from", "to", "and", "but", "or", "if", "when", "with", "by", "of", "as", "all",
    "who", "what", "which", "where", "how", "why", "is", "are", "does", "do", "did", "can",
    "please", "note", "total", "summary", "section", "table", "notes", "status", "owner",
    "signed", "sponsor", "date", "location", "account", "manager", "attendees", "supports",
    "parse", "sum", "one", "staging", "production", "decommission",
}
HEADING_WORDS = {
    "overview", "introduction", "summary", "background", "scope", "terms", "pricing",
    "payment", "contacts", "agenda", "attendees", "decisions", "action", "items", "next", "steps",
    "risks", "timeline", "budget", "notes", "appendix", "details", "conclusion", "meeting",
}

_CAP_SEQ = re.compile(
    r"\b(?:[A-Z][A-Za-z0-9&'\-]*|[A-Z]{2,})(?:\s+(?:of|&)?\s*(?:[A-Z][A-Za-z0-9&'\-]*|[A-Z]{2,}))*"
)


def words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9\-']*", text)


def stem(w: str) -> str:
    w = w.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def content_tokens(text: str) -> list[str]:
    return [stem(w) for w in words(text) if w.lower() not in STOPWORDS and len(w) > 1]


def strip_markup(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"^#+\s*", "", text, flags=re.M)
    text = re.sub(r"[*_`>|]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def first_sentences(text: str, n: int = 2, max_chars: int = 300) -> str:
    clean = strip_markup(text)
    parts = re.split(r"(?<=[.!?])\s+", clean)
    out = " ".join(p for p in parts[:n] if p).strip()
    if len(out) > max_chars:
        out = out[: max_chars - 1].rsplit(" ", 1)[0] + "…"
    return out


def keywords(text: str, k: int = 6) -> list[str]:
    counts = Counter(w for w in content_tokens(text) if len(w) > 3 and not w.isdigit())
    return [w for w, _ in counts.most_common(k)]


def guess_type(name: str, context: str = "") -> str:
    low = name.lower()
    last = low.split()[-1].strip(".,") if low.split() else low
    if last in ORG_SUFFIXES or any(low.endswith(" " + s) for s in ORG_SUFFIXES):
        return "Organization"
    if low.startswith("project ") or low.endswith(" project"):
        return "Project"
    if low in TECH_WORDS:
        return "Technology"
    if low in LOCATION_WORDS:
        return "Location"
    if any(w in low for w in ("offsite", "summit", "conference", "workshop", "kickoff", "review meeting")):
        return "Event"
    if low.isupper() and len(low) <= 6:
        return "Concept"
    toks = name.split()
    if len(toks) == 2 and all(t[:1].isupper() and t[1:].islower() for t in toks):
        return "Person"
    return "Concept"


def capitalised_names(text: str, multi_word_only: bool = True) -> list[str]:
    """Capitalised multi-word names (plus acronyms / known single words if not multi_word_only)."""
    found: list[str] = []
    for line in text.splitlines():
        if re.match(r"^\s*#", line):
            continue  # skip headings
        for m in _CAP_SEQ.finditer(line):
            name = m.group(0).strip(" -&'")
            toks = name.split()
            while toks and toks[0].lower() in LEADING_SKIP:
                toks = toks[1:]
            while toks and toks[-1].lower() in {"of", "&"}:
                toks = toks[:-1]
            if not toks:
                continue
            name = " ".join(toks)
            if all(t.lower() in HEADING_WORDS for t in toks):
                continue
            if len(toks) >= 2 or (not multi_word_only and (name.isupper() and len(name) >= 2 or name.lower() in TECH_WORDS | LOCATION_WORDS)):
                if len(toks) > 5:
                    continue
                found.append(name)
            elif name.lower() in TECH_WORDS or name.lower() in LOCATION_WORDS:
                found.append(name)
    seen, out = set(), []
    for n in found:
        if n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def mentions_for_text(text: str) -> list[dict]:
    return [{"name": n, "type": guess_type(n, text), "aliases": []} for n in capitalised_names(text)]


def norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def sentence_containing(text: str, needle: str) -> str | None:
    """The sentence (or line) of `text` containing `needle` (case-insensitive), verbatim."""
    low = text.lower()
    idx = low.find(needle.lower())
    if idx < 0:
        return None
    start = max(text.rfind(".", 0, idx), text.rfind("\n", 0, idx)) + 1
    ends = [e for e in (text.find(".", idx + len(needle)), text.find("\n", idx + len(needle))) if e >= 0]
    end = min(ends) if ends else len(text)
    return text[start:end].strip() or needle
