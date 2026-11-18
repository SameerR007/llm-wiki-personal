"""Every LLM call the app makes, with its prompt, JSON schema and output cleanup.

Each function takes structured inputs, builds a prompt, calls the provider and returns a
normalised Python value. Keeping prompts here means pipelines never format prompts.
"""
from __future__ import annotations

import json

from .base import LLMProvider

ENTITY_RULES = (
    "An entity is a specific, named thing that could appear in more than one file "
    "(Person, Organization, Project, Product, Technology, Event, Location, or a NAMED Concept such as GDPR). "
    "NOT entities: generic nouns (server, price), numbers, amounts, dates, actions."
)


def _msgs(system: str, user: dict | str) -> list[dict]:
    content = user if isinstance(user, str) else json.dumps(user, ensure_ascii=False, indent=1)
    return [{"role": "system", "content": system}, {"role": "user", "content": content}]


def _call(llm: LLMProvider, task: str, system: str, payload: dict, schema: dict) -> dict:
    return llm.complete(_msgs(system, payload), schema, task=task, payload=payload)


# ---- ingest -----------------------------------------------------------------
_MENTION_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "chunk": {"type": "string"},
            "entities": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "type": {"type": "string"},
                        "aliases": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["name", "type"],
                },
            },
        },
        "required": ["chunk", "entities"],
    },
}


def ingest_file(llm: LLMProvider, path: str, chunks: list[dict], seed_classes: list[str],
                want_mentions: bool = True) -> dict:
    payload = {"path": path, "chunks": chunks, "seed_classes": seed_classes, "want_mentions": want_mentions}
    if want_mentions:
        system = (
            "You index files for a knowledge graph. Given a file's chunks, return a one or two sentence "
            "summary, up to 8 keywords, and for each chunk the entities it mentions. "
            + ENTITY_RULES
            + f" Use only these types: {', '.join(seed_classes)}. Use the spelling found in the text."
        )
    else:
        system = "You index files for a knowledge graph. Return a one or two sentence summary and up to 8 keywords."
    schema = {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "keywords": {"type": "array", "items": {"type": "string"}},
            **({"mentions": _MENTION_SCHEMA} if want_mentions else {}),
        },
        "required": ["summary", "keywords"] + (["mentions"] if want_mentions else []),
    }
    out = _call(llm, "ingest_file", system, payload, schema)
    return {
        "summary": str(out.get("summary") or ""),
        "keywords": [str(k) for k in out.get("keywords") or []][:8],
        "mentions": _clean_mentions(out.get("mentions"), seed_classes),
    }


def mentions(llm: LLMProvider, path: str, chunks: list[dict], seed_classes: list[str]) -> list[dict]:
    payload = {"path": path, "chunks": chunks, "seed_classes": seed_classes}
    system = "For each chunk, list the entities it mentions. " + ENTITY_RULES + f" Types: {', '.join(seed_classes)}."
    schema = {"type": "object", "properties": {"mentions": _MENTION_SCHEMA}, "required": ["mentions"]}
    out = _call(llm, "mentions", system, payload, schema)
    return _clean_mentions(out.get("mentions"), seed_classes)


def _clean_mentions(raw, seed_classes) -> list[dict]:
    out = []
    for item in raw or []:
        ents = []
        for e in item.get("entities") or []:
            name = str(e.get("name") or "").strip()
            if not name:
                continue
            etype = e.get("type") if e.get("type") in seed_classes else "Concept"
            ents.append({"name": name, "type": etype, "aliases": [str(a) for a in e.get("aliases") or [] if a]})
        out.append({"chunk": str(item.get("chunk")), "entities": ents})
    return out


def resolve(llm: LLMProvider, new_mentions: list[dict], entities: list[dict]) -> dict[str, str | None]:
    """One LLM check of mentions against all live entity labels. Returns name -> iri | None."""
    if not new_mentions:
        return {}
    if not entities:
        return {m["name"]: None for m in new_mentions}
    payload = {"mentions": new_mentions, "entities": entities}
    system = (
        "Entity resolution. For each mention, decide whether it refers to one of the existing entities "
        "(same real-world thing, possibly spelled differently, e.g. 'IBM' and 'International Business "
        "Machines'). Return that entity's iri, or null if it is a different or new thing. Be conservative."
    )
    schema = {
        "type": "object",
        "properties": {
            "matches": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "iri": {"type": ["string", "null"]}},
                    "required": ["name", "iri"],
                },
            }
        },
        "required": ["matches"],
    }
    out = _call(llm, "resolve", system, payload, schema)
    valid = {e["iri"] for e in entities}
    result = {m["name"]: None for m in new_mentions}
    for m in out.get("matches") or []:
        name, target = m.get("name"), m.get("iri")
        if name in result and target in valid:
            result[name] = target
    return result


def resolve_properties(llm: LLMProvider, new_props: list[dict], existing: list[dict]) -> dict[str, str | None]:
    """One LLM check of proposed new property names against all live properties. Returns name -> iri | None."""
    if not new_props:
        return {}
    if not existing:
        return {p["name"]: None for p in new_props}
    payload = {"new_properties": new_props, "existing_properties": existing}
    system = (
        "Property resolution. For each proposed new property, decide whether an existing property already means "
        "the same relation (e.g. 'signatory' / 'signedBy', 'cost' / 'annualCost' when both are yearly costs), "
        "in the same direction. Return that property's iri, or null if it is a different relation. "
        "Use the examples to judge meaning. Be conservative: similar topic is not enough."
    )
    schema = {
        "type": "object",
        "properties": {
            "matches": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "iri": {"type": ["string", "null"]}},
                    "required": ["name", "iri"],
                },
            }
        },
        "required": ["matches"],
    }
    out = _call(llm, "resolve_properties", system, payload, schema)
    valid = {p["iri"] for p in existing}
    result = {p["name"]: None for p in new_props}
    for m in out.get("matches") or []:
        name, target = m.get("name"), m.get("iri")
        if name in result and target in valid:
            result[name] = target
    return result


def resolve_classes(llm: LLMProvider, new_classes: list[dict], existing: list[dict]) -> dict[str, str | None]:
    """One LLM check of proposed new class labels against all live classes. Returns label -> iri | None.

    new_classes: [{label, description, example}]; existing: [{iri, label, description, examples}].
    Missing, malformed or unknown answers count as "no match"."""
    if not new_classes:
        return {}
    result: dict[str, str | None] = {str(c["label"]): None for c in new_classes if c.get("label")}
    if not existing or not result:
        return result
    payload = {"new_classes": new_classes, "existing_classes": existing}
    system = (
        "Class resolution. For each proposed new class, decide whether an existing class already stands for the same "
        "kind of thing (e.g. 'Agreement' / 'Contract', 'Company' / 'Organization', 'Staff Member' / 'Person'). "
        "Use the descriptions and the example members to judge. Return that class's iri, or null if the proposed "
        "class is a genuinely different kind of thing. Be conservative: a related topic is not enough, and a narrower "
        "kind that the examples show is kept apart from its parent is not the same class."
    )
    schema = {
        "type": "object",
        "properties": {
            "matches": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"label": {"type": "string"}, "iri": {"type": ["string", "null"]}},
                    "required": ["label", "iri"],
                },
            }
        },
        "required": ["matches"],
    }
    out = _call(llm, "resolve_classes", system, payload, schema)
    valid = {c["iri"] for c in existing}
    matches = out.get("matches") if isinstance(out, dict) else None
    for m in matches if isinstance(matches, list) else []:
        if not isinstance(m, dict):
            continue
        label, target = m.get("label"), m.get("iri")
        if isinstance(label, str) and label in result and isinstance(target, str) and target in valid:
            result[label] = target
    return result


# ---- query ------------------------------------------------------------------
def query_terms(llm: LLMProvider, question: str) -> dict:
    payload = {"question": question}
    system = (
        "Extract from the question: names (specific named things, as written) and type words "
        "(kinds of things asked about, e.g. 'contracts', 'vendors'; also the thing a question is about when it is "
        "not a name, e.g. 'parking' in 'Who pays for parking?'). Set 'list_question' to true only when the "
        "answer is a SET of distinct items that may be spread over several documents ('Which contracts did X sign?', "
        "'Who attended the kickoff?', 'List our vendors', 'What budget items does Phoenix have?'). Set it to false "
        "for one single fact or value, including a number or a total: 'Who leads Phoenix?', 'How many people work "
        "at Helios?', 'What is the total budget?'.\n"
        "Also classify the question's 'shape': fact (one stated fact or value), list (a set of items), "
        "comparison (two or more things compared), negation (items that do NOT have something), "
        "connection (how two named things are related), why (a reason or cause), how (a process or method), "
        "summary (an overview of something), yesno (a yes/no check). "
        "Set 'needs_links' to true only when the answer has to follow links across several things "
        "(e.g. 'What does the shipping vendor for Atlas charge?' goes Atlas -> vendor -> fee; any connection "
        "question; negation over a relation), false when the answer sits on one thing or in one passage. "
        "Do not answer the question."
    )
    schema = {
        "type": "object",
        "properties": {
            "names": {"type": "array", "items": {"type": "string"}},
            "type_words": {"type": "array", "items": {"type": "string"}},
            "list_question": {"type": "boolean"},
            "shape": {"type": "string", "enum": list(SHAPES)},
            "needs_links": {"type": "boolean"},
        },
        "required": ["names", "type_words", "list_question", "shape", "needs_links"],
    }
    out = _call(llm, "query_terms", system, payload, schema)
    shape = out.get("shape") if out.get("shape") in SHAPES else ("list" if out.get("list_question") is True else "fact")
    return {"names": [str(n) for n in out.get("names") or []], "type_words": [str(t) for t in out.get("type_words") or []],
            "list_question": out.get("list_question") is True or shape in ("list", "negation"),
            "shape": shape, "needs_links": out.get("needs_links") is True or shape in ("connection", "negation")}


SHAPES = ("fact", "list", "comparison", "negation", "connection", "why", "how", "summary", "yesno")
# shapes the graph leads (structured, relational); the others are led by the text
GRAPH_LED = frozenset({"fact", "list", "comparison", "negation", "connection", "yesno"})


def match(llm: LLMProvider, question: str, names: list[str], type_words: list[str], entities: list[dict], classes: list[dict]) -> dict:
    payload = {"question": question, "names": names, "type_words": type_words, "entities": entities, "classes": classes}
    system = (
        "Match the names and type words to the graph. Return the iris of the entities the names refer to "
        "(exact or different spellings of the same thing) and the iris of the classes the type words refer to. "
        "A word for a thing that is not a class ('parking', 'payroll') also matches the entities that ARE that "
        "thing or a specific form of it ('Visitor parking', 'Office – Parking costs'); return those entities too, "
        "but not entities that are merely related to it. "
        "Only return iris from the lists. Return empty lists if nothing matches."
    )
    schema = {
        "type": "object",
        "properties": {
            "entities": {"type": "array", "items": {"type": "string"}},
            "classes": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["entities", "classes"],
    }
    out = _call(llm, "match", system, payload, schema)
    valid_e = {e["iri"] for e in entities}
    valid_c = {c["iri"] for c in classes}
    return {
        "entities": [e for e in out.get("entities") or [] if e in valid_e],
        "classes": [c for c in out.get("classes") or [] if c in valid_c],
    }


_SPARQL_RULES = (
    "Prefixes kg:, res:, rdf:, rdfs:, skos:, xsd: are predefined. Write every entity and resource IRI in full "
    "angle brackets exactly as given (e.g. <http://kg.local/resource/ent/acme_corp>); never shorten them to res:. "
    "Do not use FROM or GRAPH. Return labels (rdfs:label) for entities where useful. "
    "DO NOT filter by class (?x a kg:SomeClass) when a property already constrains the variable: classes in this "
    "graph can be inconsistent (the same kind of thing may be typed Contract, Agreement or Document), so a class "
    "filter loses answers. Use a class pattern only for a variable that nothing else constrains. "
    "Never compute values: no arithmetic (+ - * /) and no COUNT/SUM/AVG/MIN/MAX; select the stated values only "
    "(such a query is rejected)."
)

_ROUTE_SCHEMA = {
    "type": "object",
    "properties": {
        "route": {"type": ["string", "null"]},
        "sparql": {"type": ["string", "null"]},
        "reason": {"type": "string"},
    },
    "required": ["route", "sparql"],
}


def _sparql_out(out: dict) -> dict:
    q = out.get("sparql")
    route = out.get("route")
    return {"sparql": q.strip() if isinstance(q, str) and q.strip() else None, "reason": str(out.get("reason") or ""),
            "route": route.strip() if isinstance(route, str) and route.strip() else ""}


def write_sparql(llm: LLMProvider, question: str, matched_entities: list[dict], matched_classes: list[dict],
                 description: list[dict], inserted_triples: list[dict] | None = None,
                 schema_map: list[str] | None = None, start_classes: list[str] | None = None) -> dict:
    """Plan a route from the anchors to the answer over the class-level schema map, then write ONE
    SELECT following it. Returns {sparql | None, route, reason}."""
    payload = {
        "question": question,
        "matched_entities": [e["iri"] for e in matched_entities],
        "matched_entity_labels": {e["iri"]: e["label"] for e in matched_entities},
        "matched_classes": [c["iri"] for c in matched_classes],
        "description": description,
        "start_classes": start_classes or [],
        "schema_map": schema_map or [],
    }
    if inserted_triples is not None:
        payload["inserted_triples"] = inserted_triples
    system = (
        "You answer a question from a knowledge graph by planning a route and writing ONE SPARQL 1.1 SELECT.\n"
        "- 'matched_entities' are the anchors the question names; 'description' lists their own facts one level "
        "in both directions (s --p--> o; an anchor can be the subject or the object).\n"
        "- 'schema_map' lists, at class level, every property linking the classes reachable from the anchors' "
        "classes ('start_classes'), e.g. 'Contract --forProject--> Project (2)' = 2 facts link a Contract to a "
        "Project; 'value' means a literal. Properties can be followed in either direction.\n"
        "- The answer is often NOT on the anchor itself but on a neighbouring entity (e.g. the fee sits on the "
        "contract that points at the project the question names). Plan a route from the anchors to the answer, of "
        "whatever length the question needs, in either direction, through intermediate entities, using only "
        "properties in 'description', 'schema_map' (and 'inserted_triples' if given). Write it in 'route', e.g. "
        "'Project <-forProject- Contract -perParcelFee-> value'.\n"
        "- Then write ONE SELECT that follows the route, starting from the anchor IRIs. "
        "If SEVERAL routes in the map lead to a value for what is asked (e.g. a price on a contract AND an amount "
        "on a budget line for the same project, vendor or item), do not pick one: combine them with UNION in the "
        "same SELECT, one row per value, with a variable naming where it comes from (e.g. ?item / ?itemLabel), so "
        "every value is shown with its own source. Put all routes in 'route', separated by ' | '. "
        + _SPARQL_RULES + "\n"
        "- Only if no route in the map fits the question, return sparql = null, route = null and say why in 'reason' "
        "(e.g. 'no matching terms')."
    )
    out = _call(llm, "write_sparql", system, payload, _ROUTE_SCHEMA)
    return _sparql_out(out)


def explore_route(llm: LLMProvider, question: str, matched_entities: list[dict], tried: list[dict],
                  neighbourhood: list[dict], schema_map: list[str], round_no: int, rounds_left: int) -> dict:
    """The planned query found nothing: look at the real neighbours and either write a new SELECT or
    pick groups to look further from. Returns {sparql | None, route, expand: [group id], reason}."""
    payload = {
        "question": question,
        "matched_entities": [e["iri"] for e in matched_entities],
        "matched_entity_labels": {e["iri"]: e["label"] for e in matched_entities},
        "tried_queries": tried,
        "neighbourhood": neighbourhood,
        "schema_map": schema_map,
        "round": round_no,
        "rounds_left_after_this": rounds_left,
    }
    system = (
        "A planned SPARQL route found no rows ('tried_queries'). 'neighbourhood' shows what is ACTUALLY linked to "
        "the entities at the route's dead end / around the anchors, grouped by property with counts "
        "(e.g. 'Bluewave (Organization) <-signedBy- 240 Contract'; member labels and literal values are listed only "
        "for small groups). Using it and 'schema_map', either:\n"
        "- write ONE new SPARQL 1.1 SELECT that reaches the answer (put the path in 'route'), or\n"
        "- if the answer is further away, list in 'expand' the ids of the groups to look into next "
        "(only when rounds are left), with sparql = null.\n"
        + _SPARQL_RULES + " Use the full IRIs given in 'neighbourhood' and 'matched_entities'.\n"
        "If nothing here can lead to the answer, return sparql = null, expand = [] and say why in 'reason'."
    )
    schema = {
        "type": "object",
        "properties": {**_ROUTE_SCHEMA["properties"], "expand": {"type": "array", "items": {"type": "string"}}},
        "required": ["route", "sparql", "expand"],
    }
    out = _call(llm, "explore_route", system, payload, schema)
    res = _sparql_out(out)
    res["expand"] = [str(x) for x in out.get("expand") or []]
    return res


def extract_links(llm: LLMProvider, question: str, chunks: list[dict], question_entities: list[dict],
                  unlinked: list[dict], entities_in_chunks: list[dict], properties: list[dict]) -> dict:
    """Facts were stored that do not connect to anything the question names. Ask once for the facts in the
    same chunks that link them (same output shape as extract, without 'answerable')."""
    payload = {"question": question, "question_entities": question_entities, "unlinked_entities": unlinked,
               "chunks": chunks, "entities_in_chunks": entities_in_chunks, "existing_properties": properties}
    system = (
        "Facts were just stored about 'unlinked_entities', but nothing in the graph connects them to the "
        "'question_entities' the question names, so the answer cannot be found from the question. From the chunks "
        "ONLY, extract the facts that link them (directly or through other entities): e.g. Priya Nair -owns-> "
        "Project Atlas, Hosting Services Contract -forProject-> Project Phoenix. Every fact needs a receipt with "
        "the EXACT quote copied from its chunk; never infer a link the text does not state. Reuse existing "
        "entities ('existing' iri, or object.iri for one in entities_in_chunks / question_entities / "
        "unlinked_entities) and existing properties (property.iri). Same format as fact extraction: 'entities' "
        "[{key, label, existing?, class?}] and 'facts' [{subject (entity key), property {iri | name, kind}, "
        "object {iri | entity | value, datatype}, receipts [{chunk, quote}]}]. If the chunks state no link, return "
        "empty lists."
    )
    schema = {"type": "object",
              "properties": {"entities": {"type": "array", "items": {"type": "object"}},
                             "facts": {"type": "array", "items": {"type": "object"}}},
              "required": ["entities", "facts"]}
    out = _call(llm, "extract_links", system, payload, schema)
    return {"entities": list(out.get("entities") or []), "facts": list(out.get("facts") or [])}


def extract(llm: LLMProvider, question: str, chunks: list[dict], entities_in_chunks: list[dict],
            properties: list[dict], classes: list[dict], question_entities: list[dict] | None = None) -> dict:
    payload = {
        "question": question,
        "question_entities": question_entities or [],
        "chunks": chunks,
        "entities_in_chunks": entities_in_chunks,
        "existing_properties": properties,
        "classes": classes,
    }
    system = (
        "Extract the facts needed to answer the question from the chunks ONLY.\n"
        "First decide 'answerable': true only if the chunks EXPLICITLY state the answer (or part of it). Chunks that "
        "are merely on a related topic, or about a different entity than the one asked about, do not count. "
        "If answerable is false, return empty 'entities' and 'facts' and say why in 'reason'. "
        "Extract only facts that help answer this question, nothing else from the chunks. Rules:\n"
        "- 'question_entities' are the things the question names. Store the WHOLE chain from them to the answer, "
        "not only the final fact: every fact that links a question entity to the entity holding the answer (who "
        "owns it, which project a contract is for, which contract a fee is in), each with its own quote. E.g. "
        "'Who does the owner of the Atlas rollout report to?' with 'Priya Nair owns the rollout and reports to Maria "
        "Lopez' gives Priya Nair -owns-> Project Atlas AND Priya Nair -reportsTo-> Maria Lopez. A fact that does "
        "not connect back to a question entity cannot be found again later.\n"
        "- A fact must be stated by its quote. Never compute, count, sum, convert or infer a value "
        "(a list of three names is not a headcount of 3; a contract value is not what someone else charges).\n"
        "- Entities must appear in the chunk text (never create one that is only in the question).\n"
        "- Reuse existing entities (give 'existing' iri).\n"
        "- 'existing_properties' are the properties the graph already uses for these entities and their classes, "
        "with how each is used ('used_as', 'example'). If one means the same thing as the fact you extract, you MUST "
        "reuse it (property.iri) instead of a new name, even if the wording differs (signatory / signed by / signer "
        "= signedBy), and keep its direction (subject and object the same way round as in its 'used_as'). "
        "Make a new property only when none of them fits.\n"
        "- 'classes' are the classes the graph already has, each with a description and up to 3 'examples' (labels of "
        "its members). For each new entity choose a class: {choice:'existing', iri} for the SAME KIND of thing, even if "
        "the wording differs (an 'agreement' is a Contract unless the graph has a separate Agreement class; a 'firm' is "
        "an Organization); {choice:'subclass', label, parent, description} only for a real narrower kind of an existing "
        "class; {choice:'new', label, description} only when no class fits. Never type a named document, organisation, "
        "person or project as the generic 'Entity' or 'Concept' class when a more specific class fits. If an entity in "
        "entities_in_chunks has the generic type Entity or Concept and the chunks show what kind of thing it is, give "
        "it 'existing' plus a 'class' as for a new entity. "
        "New properties: {name (camelCase), kind: 'object'|'datatype', description}.\n"
        "- Tables: a chunk that starts with 'Sheet: <name>' (or has lines of cells separated by ' | ') is a table: "
        "its first line after the sheet name is the header, every following line is one row. When the question is "
        "about the rows and a row describes a thing (a budget line, an invoice line, an order, a task), make EACH row "
        "its own entity: label it from the row's identifying columns joined with ' – ' (e.g. 'Project Phoenix – "
        "Kubernetes training'), and give it a fact per other column (amount, vendor, owner, a link to the project "
        "entity, ...), each quoted from that row's line exactly as written (e.g. 'Project Phoenix | Acme Corp | "
        "Kubernetes training | 6000 | Tom Becker'). Do not compress rows into values on a parent entity (no "
        "'budgetedAnnualCost' on the project for one row) and do not skip rows that answer the question.\n"
        "- When a fact's value is a person, organisation, place, project or other named thing, make the object an "
        "entity: object.iri for one in entities_in_chunks, or object.entity = the key of an entity you list. "
        "Never put its name in object.value.\n"
        "- If different chunks state different values for what is asked (a contract price and a budget amount, two "
        "dates), extract each of them with its own receipt; never keep only one.\n"
        "- Give every fact a property that says what the relation or value IS (forProject, annualCost, owner), "
        "never one that only says two things are related.\n"
        "- Literal values go in object.value with object.datatype (xsd:decimal, xsd:integer, xsd:date, xsd:string); numbers without currency symbols; "
        "put the currency in a separate fact.\n"
        "- Every fact lists receipts: one per chunk that states it, each with the EXACT quote copied from that chunk. "
        "Only chunks that state the fact."
    )
    schema = {
        "type": "object",
        "properties": {
            "answerable": {"type": "boolean"},
            "reason": {"type": "string"},
            "entities": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string"},
                        "label": {"type": "string"},
                        "existing": {"type": ["string", "null"]},
                        "aliases": {"type": "array", "items": {"type": "string"}},
                        "class": {"type": "object"},
                    },
                    "required": ["key", "label"],
                },
            },
            "facts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "subject": {"type": "string"},
                        "property": {"type": "object"},
                        "object": {"type": "object"},
                        "receipts": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {"chunk": {"type": "string"}, "quote": {"type": "string"}},
                                "required": ["chunk", "quote"],
                            },
                        },
                    },
                    "required": ["subject", "property", "object", "receipts"],
                },
            },
        },
        "required": ["answerable", "entities", "facts"],
    }
    out = _call(llm, "extract", system, payload, schema)
    # Strict: a missing flag counts as "not answerable".
    answerable = out.get("answerable") is True
    return {"answerable": answerable, "reason": str(out.get("reason") or ""),
            "entities": list(out.get("entities") or []) if answerable else [],
            "facts": list(out.get("facts") or []) if answerable else []}


def recheck(llm: LLMProvider, file_path: str, entity: dict, properties: list[dict], chunks: list[dict]) -> list[dict]:
    payload = {"file": file_path, "entity": entity, "properties": properties, "chunks": chunks}
    system = (
        "Re-check known properties of one entity against this file. For each property, say whether the chunks "
        "state a value for this entity. If so give the value (same format as the known values; reuse a known value "
        "string exactly if it is the same value), the chunk id and the EXACT quote copied from the chunk."
    )
    schema = {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "property": {"type": "string"},
                        "stated": {"type": "boolean"},
                        "value": {"type": ["string", "null"]},
                        "chunk": {"type": ["string", "null"]},
                        "quote": {"type": ["string", "null"]},
                    },
                    "required": ["property", "stated"],
                },
            }
        },
        "required": ["results"],
    }
    out = _call(llm, "recheck", system, payload, schema)
    return [r for r in out.get("results") or [] if isinstance(r, dict) and r.get("property")]


def answer(llm: LLMProvider, question: str, rows: list[dict], sources: list[dict], pending: bool) -> dict:
    """Returns {answers_question: bool, text}. A missing flag counts as not answering."""
    payload = {"question": question, "rows": rows, "sources": sources, "pending_review": pending}
    system = (
        "Answer the question using ONLY the SPARQL result rows and their source quotes. Be concise. "
        "If rows show conflicting values, show all of them with their sources. Do not add outside knowledge.\n"
        "Set 'answers_question' to true only if the rows and quotes directly answer what was asked. If they are about "
        "something else (another entity, a related topic) or would need a guess or a calculation, set it to false."
    )
    schema = {"type": "object", "properties": {"answers_question": {"type": "boolean"}, "text": {"type": "string"}},
              "required": ["answers_question", "text"]}
    out = _call(llm, "answer", system, payload, schema)
    return {"answers_question": out.get("answers_question") is True, "text": str(out.get("text") or "")}



# ---- hybrid answer ---------------------------------------------------------------
def compose_answer(llm: LLMProvider, question: str, shape: str, facts: list[dict], chunks: list[dict],
                   graph_leads: bool) -> dict:
    """One answer from graph facts AND text passages. Every sentence cites its evidence.

    facts:  [{id: "F1", statement, file(s), quotes, conflicts_with: [ids]}]
    chunks: [{id: "C1", file, text}]
    Returns {status: answered|partial|not_found, sentences: [{text, evidence: [{id, quote}]}], missing, reason}.
    """
    payload = {"question": question, "question_shape": shape,
               "leading_evidence": "graph facts" if graph_leads else "text passages",
               "facts": facts, "passages": chunks}
    system = (
        "Answer the question from the evidence ONLY: graph facts (F ids, each extracted from a quoted file) and "
        "text passages (C ids, verbatim file text). Never use outside knowledge, never guess.\n"
        "Write the answer as short sentences, each with a 'kind':\n"
        "- claim: states something from the files. It MUST list its evidence [{id, quote}], quote copied from that "
        "passage (C id) or that fact's quotes (F id).\n"
        "- calculation: works something out from stated values (a sum, a difference, a count of listed items, an end "
        "date from a start date and a duration). Show the working, e.g. 'Together that is EUR 48,000 + EUR 6,000 = "
        "EUR 54,000.' It MUST list the evidence for every input.\n"
        "- explanation: connecting or clarifying text that helps the reader (e.g. 'In short, both contracts were "
        "signed by the CFO.'). It needs no evidence but must not add any fact, number, name or cause that the claims "
        "do not already state.\n"
        "Rules:\n"
        "- Facts link things across files (who signed what, which project uses which vendor); passages hold "
        "explanations, reasons and conditions. Use both. The 'leading_evidence' says which usually carries the answer "
        "for this kind of question, but use whatever actually answers it.\n"
        "- A fact and the passage it was taken from must agree; if the passage now says otherwise, trust the passage. "
        "Facts or passages from DIFFERENT files that disagree are a conflict: state both values with their files, "
        "pick no winner.\n"
        "- Numbers in claims are written as stated. Working something out from stated values is fine as a calculation "
        "(show the parts and the result). Never assume an input that is not stated: a list of three people at a "
        "meeting is not a company's headcount.\n"
        "- A 'negation' question (items that do NOT have X): name the items whose facts or passages show they have "
        "something else instead, and say that the files state no such link for them.\n"
        "- Each passage has its file path and a 'file_summary' saying what the file is about: use it to know what a "
        "section refers to (e.g. whose team a '## Team' section lists). Cite every passage a sentence relies on, "
        "including the one that links its parts (X runs project P + P uses vendor V).\n"
        "- status: 'answered' when the evidence states the answer; 'partial' when it states PART of what was asked "
        "(one of two things asked, or the answer without a condition that was asked about; say in 'missing' what is "
        "not stated); 'not_found' when the thing asked for is not stated at all (then no sentences), even if "
        "related information exists: other roles are not the role asked about, people at a meeting are not a "
        "headcount. Do not answer with related facts plus 'X is not stated'. A yes/no question whose evidence states "
        "the scope of the thing asked about (e.g. a service stated only for another country, or only up to a "
        "limit) is answered from that scope: say what is stated (status 'partial' if the files do not say "
        "outright yes or no). A question built on a false premise "
        "(asks why something happened that no evidence says happened) is not_found, with the reason.\n"
        "- Reply in the language of the question."
    )
    schema = {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["answered", "partial", "not_found"]},
            "sentences": {"type": "array", "items": {"type": "object", "properties": {
                "kind": {"type": "string", "enum": ["claim", "calculation", "explanation"]},
                "text": {"type": "string"},
                "evidence": {"type": "array", "items": {"type": "object", "properties": {
                    "id": {"type": "string"}, "quote": {"type": "string"}}, "required": ["id"]}}},
                "required": ["text", "evidence"]}},
            "missing": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": ["status", "sentences"],
    }
    out = _call(llm, "compose_answer", system, payload, schema)
    status = out.get("status") if out.get("status") in ("answered", "partial", "not_found") else "not_found"
    sents = []
    for x in out.get("sentences") or []:
        if not isinstance(x, dict) or not str(x.get("text") or "").strip():
            continue
        ev = [{"id": str(e.get("id") or ""), "quote": str(e.get("quote") or "")}
              for e in x.get("evidence") or [] if isinstance(e, dict) and e.get("id")]
        kind = x.get("kind") if x.get("kind") in ("claim", "calculation", "explanation") else "claim"
        sents.append({"kind": kind, "text": str(x["text"]).strip(), "evidence": ev})
    return {"status": status, "sentences": sents, "missing": str(out.get("missing") or ""),
            "reason": str(out.get("reason") or "")}


def check_answer(llm: LLMProvider, question: str, items: list[dict]) -> dict:
    """Independent review of a whole answer against the FULL evidence it cites.

    items: [{id, kind: claim|calculation|explanation, sentence, evidence: [full passage / fact text]}].
    Returns {verdicts: id -> {ok, why}, answers_question: bool, why}. Missing verdicts count as not ok."""
    if not items:
        return {"verdicts": {}, "answers_question": False, "why": "empty answer"}
    payload = {"question": question, "answer": items}
    system = (
        "You review an answer before it is shown. For each sentence, judge it against ONLY its own evidence (the "
        "full passages and facts it cites; the answer's own quotes are not shown, judge against the source text). "
        "Each passage names its file and a short file summary: use them to know what the passage is about (a "
        "'## Leadership' section of a company's overview file is about that company); the claim itself must be "
        "stated in the passage. A sentence that cites several sources may combine them (A runs P in one, P uses "
        "V in another).\n"
        "- claim: ok only if the evidence explicitly states it and the source really is about what the sentence "
        "says (right thing, right value). A related topic is not support. Judge the meaning, not the wording: a "
        "paraphrase, synonym, abbreviation or translation of what the source states is support ('head of sales' "
        "or 'VP Sales' for 'Vice President of Sales'; the answer may be in another language than the source). A "
        "table row states its values together with its column headers (a column 'Monthly fee (USD)' states a "
        "monthly amount in dollars for that row). A reason or purpose is supported when the source presents it as "
        "the reason, including a problem and the step taken against it stated together ('Backups were failing. "
        "Anna ordered new disks.' supports 'Anna ordered new disks because backups were failing'); a cause the "
        "source never connects to the thing is not support. A sentence saying the files state no such link or "
        "value for something is ok when none of its evidence states one (it reports what the evidence lacks). For a "
        "'which do not' question, 'X does not have Y' is ok when its evidence shows X with something else instead "
        "and none of its evidence links X to Y.\n"
        "- calculation: ok only if every input value is stated in its evidence and the arithmetic or date "
        "working is correct. Inputs that are assumed rather than stated (counting meeting attendees as a headcount) "
        "are not ok.\n"
        "- explanation: ok if it only connects or clarifies what the other sentences say; not ok if it adds a new "
        "fact, number, name, cause or conclusion that no evidence states.\n"
        "Then judge the whole answer: answers_question is true only if the ok sentences actually answer the question "
        "that was asked (about the same thing), not a different question. A yes/no question is answered by stating "
        "what the files say about it, also when that means 'no' or 'only partly' (e.g. the service is stated for "
        "another country only). A list question is answered by the items found, a 'which do not' question by the "
        "items whose evidence shows something else instead. An answer that only gives related information and "
        "says the thing asked for is not stated (other roles when asked for the CEO; meeting attendees when asked "
        "for a headcount) does NOT answer the question. Judge strictly; no outside knowledge."
    )
    schema = {"type": "object", "properties": {
        "verdicts": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "ok": {"type": "boolean"}, "why": {"type": "string"}}, "required": ["id", "ok"]}},
        "answers_question": {"type": "boolean"}, "why": {"type": "string"}},
        "required": ["verdicts", "answers_question"]}
    out = _call(llm, "check_answer", system, payload, schema)
    ids = {i["id"] for i in items}
    verdicts = {i: {"ok": False, "why": "no verdict"} for i in ids}
    for v in out.get("verdicts") or []:
        if isinstance(v, dict) and v.get("id") in ids:
            verdicts[v["id"]] = {"ok": v.get("ok") is True, "why": str(v.get("why") or "")}
    return {"verdicts": verdicts, "answers_question": out.get("answers_question") is True, "why": str(out.get("why") or "")}


# ---- suggested questions (empty chat screen) ------------------------------------------
def suggest_questions(llm: LLMProvider, files: list[dict], entities: list[dict], n: int = 4) -> list[str]:
    """A few short starter questions a person could ask about THESE files (one light call per Sync).

    files: [{path, title, summary, keywords}]; entities: [{label, type, mentions}] (most mentioned first)."""
    if not files:
        return []
    payload = {"files": files, "entities": entities, "n": n}
    system = (
        f"You suggest {n} short questions a person could ask about their own files, shown as starters on an empty "
        "chat screen. Each question must be answerable from these files (use the summaries, keywords and named "
        "things given), specific (name the thing it is about), under 70 characters, and varied (a fact, a list, a "
        "why/how, a summary; spread over different files). Write every question in the main language of the files "
        "(the language of the summaries and titles, not English by default). No numbering, no quotes, no invented "
        "names or numbers."
    )
    schema = {"type": "object", "properties": {"questions": {"type": "array", "items": {"type": "string"}}},
              "required": ["questions"]}
    out = _call(llm, "suggest_questions", system, payload, schema)
    seen, result = set(), []
    for q in out.get("questions") or []:
        q = " ".join(str(q).split()).strip().strip('"').strip()
        if q and q.lower() not in seen and len(q) <= 140:
            seen.add(q.lower())
            result.append(q)
    return result[:n]
