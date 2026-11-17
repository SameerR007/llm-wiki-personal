
# Knowledge Graph System Design
 · 

## Guiding principles
The graph starts as a cheap, broad map of every source and grows deep only where users ask questions.
- The raw source is ground truth. Every file or item becomes one node with its summary and metadata; its full content lives in its chunk nodes, split along sections. The AI never alters the file or its chunks.
- Ingest is cheap and broad; queries are deep and narrow. Ingest records that things are connected. Queries record how they are connected.
- Nothing is deleted, only added. Every AI addition lands in its own named graph with provenance. Reviewers (the user or the checker LLM) accept or reject graphs instead of deleting them. The only deletion is a purge of hidden items that you start yourself.
- Every part is swappable. Sources, parsers, LLM, embeddings, vector store and graph store each sit behind a small interface.

## Architecture
A locally hosted web app talks to one FastAPI backend, where an ingest pipeline and a query agent share the same graph store, vector store and LLM.
[diagram: system architecture · UI, two pipelines, three stores, checker]
Both pipelines read and write all three stores. The graph store is the center of the system, and the checker LLM only adds review triples to it.

## Data model
The graph is split into layers, and each layer is a set of named graphs, so every triple says who made it and why.
It is still one graph in one database. A named graph is not a separate file: it is a label stored as a fourth field on each triple, (subject, predicate, object, graph). Queries see all labels together as one graph by default. The labels exist so the system can act on groups of triples:
- highlight exactly what one question added
- reject one enrichment without touching anything else
- rebuild one file's triples when that file changes
- leave question nodes out of answers
A "layer" is just a family of labels with the same purpose.
Layer
 | Named graph
 | Contents
 | Written by
 | 
Ontology
 | kg:graph/ontology
 | Classes and properties, each with a status: core, proposed or accepted
 | Seed, then the agent proposes and auto-accepted by default; with the "Auto-accept" toggle off, you accept in the UI; in phase 2 the checker LLM suggests verdicts and you confirm
 | 
Source / structure
 | kg:graph/source/<item> (one per file)
 | Folder, File and Chunk nodes; full content, hash, MIME type, path
 | Ingest; rebuilt on Sync, only if the file changed
 | 
Ingest enrichment
 | kg:graph/ingest/<item>
 | Summary, keywords, entity mentions
 | Ingest LLM
 | 
Similarity
 | kg:graph/similarity
 | possiblyRelatedTo links between chunks in different files, with scores
 | Embeddings
 | 
Query enrichment
 | kg:graph/enrich/<query-id>
 | Typed entities, relations and evidence created for one question
 | Query agent
 | 
Questions
 | kg:graph/questions
 | One kg:Question node per asked question, stored as asked, linked to the facts it created and the facts it used; hidden in the viewer, never read by chat; shown in the viewer with "Include questions" on
 | Query agent
 | 
Meta / provenance
 | kg:graph/meta
 | Which process made each graph, from which file version and question; its review status (PROV-O)
 | System
 | 
Terms used in this doc.
Term
 | What it is
 | Example
 | When a source changes
 | 
Entity
 | A node for one real thing; its identity only
 | res:ent/acme_corp (Acme Corp)
 | Never replaced, so every link to it survives; marked orphaned once no current file mentions it
 | 
Fact
 | One triple about an entity: subject, property, value or other entity
 | contract annualCost 50000
 | Old fact superseded, new fact added
 | 
Property
 | The middle of a fact, defined in the ontology
 | kg:annualCost
 | Unchanged while used; marked unused (hidden like stale items) once no live fact uses it
 | 
Receipt
 | The quote and chunk that back one fact
 | "at €50,000 per year", acme_contract-1
 | Goes stale when its chunk changes
 | 
An entity's "properties" are simply the facts whose subject is that entity, so updating an entity means updating its facts. Even a rename is a fact (a new label), and the old name is kept as an alias.
Hidden means inert. Stale, superseded, removed, orphaned, unused, retired and rejected items are kept only for history. They appear only in the viewer, with "Show stale" on. No chat query, term lookup or entity resolution ever reads them. If the same thing turns up again, it is created fresh. A "Purge hidden items" action permanently deletes them, so they stop cluttering the viewer. It first previews the counts by kind (for example 120 stale facts and 8 orphaned entities), can be limited to items hidden before a chosen date, and offers a backup export before it runs. It is the one deliberate exception to "nothing is deleted", and only you can start it.
Core ontology (seed).
- Source classes: kg:Source, kg:Folder, kg:Document, kg:Chunk
- Entity classes: kg:Entity, with subtypes Person, Organization, Project, Product, Technology, Event, Location and Concept. This is a starting set, not a fixed one: query-time extraction can propose new classes (such as kg:Contract) with status proposed, and once accepted, later syncs extract them too
- Question class: kg:Question; each question is a node
- Structure properties: kg:contains / kg:inFolder, kg:hasChunk, kg:content, kg:summary, kg:contentHash
- Linking properties: kg:mentions, kg:possiblyRelatedTo
- Provenance properties: kg:triggeredBy (graph to question), prov:wasDerivedFrom (graph to chunk or file)
Questions without clutter. Question nodes live in their own named graph, kg:graph/questions, and the viewer hides them by default. Every question is stored exactly as asked, with no merging for now; an LLM can group similar questions later, in a batch. Each question records what it did: the facts it created (through its enrichment graph), the existing facts it used to answer (kg:usedFact), or that it created and used none. That shows whether similar questions relied on the same facts. Chat queries never read that graph, ever; the "Include questions" toggle only shows question nodes in the viewer. The backend, not the LLM, sets which graphs a query may read, so this is deterministic.
Evidence. Every extracted fact also gets a statement node: rdf:Statement, plus kg:evidence with the exact quote and kg:fromChunk. In the UI, clicking an edge shows the sentence it came from, which makes checking the AI's work practical. One fact can carry several receipts, one per supporting file, and staleness is tracked per receipt.
Full content. At large scale, full text lives on Chunk nodes and the File node carries the summary. The File node's content can always be rebuilt from its chunks.

## Ingest flow
Ingest runs only when you press Sync; nothing runs automatically, so nothing costs money without your say. Sync processes only what differs from the last run.
The Sync button.
- Scan, free. List all files, hash them and compare with the stored hashes. Show a preview, for example: 3 new, 2 changed, 1 deleted, about 40 LLM calls.
- Confirm, then run on the difference only:
- New file: full ingest. Its mentions resolve against existing entities and its similarity is computed against existing files, so it connects to what is already there. General facts are not extracted, since no question has touched it. But if it mentions an entity that already has facts (Acme already has an annualCost), those known properties are re-checked in this file only. Same value: the fact gains a new receipt pointing at this file's chunk, so it now has one receipt per confirming file. Different value: a new fact is added with its receipt from this chunk, and the old fact stays live, because its file still exists. The two are linked as conflicting (kg:conflictsWith), and answers show both with their sources, so you can see which file is wrong and fix it. After the fix and a Sync, the wrong fact loses its receipt and goes stale. Superseding applies only to a new version of the same file. Entities this file names that don't exist yet are created, exactly as at the initial ingest, but get no facts until a question needs them. If it replaces an older file under a new name, mark it in the UI as a new version of that file, and it is handled like a changed file. In the Sync preview, each new file has a "New version of…" picker that suggests likely predecessors (similar name, summary similarity 0.9 or higher); you pick one or leave it empty. The same action exists later on the file's inspector. 
- Changed file: its source and ingest graphs are rebuilt. Then its facts are re-checked by entity, not re-extracted from scratch: for each entity this file backed facts about, the properties already known (Acme's annualCost) are read again from the new version. Same value: the fact gets a fresh receipt. New value: the new fact is added with its receipt from this file. If the old fact's only receipt was this file, the old fact is marked superseded. If other current files still back the old fact, it stays live and the two facts are linked as conflicting, exactly as with a new file. Value gone: only this file's receipt goes stale. A fact becomes stale only when no current file supports it any more, so a fact also backed by budget_2026.xlsx stays live. Changes land in a fresh enrichment graph. Entities follow the same rule through their mentions: mentions are re-extracted from the new version, and an entity that no current file mentions any more is marked orphaned, hidden like other stale items, and kept. The Sync preview counts these re-runs in its cost estimate.
- Deleted file: marked removed and hidden from answers, but kept. Facts backed only by this file become stale, and entities mentioned only in this file become orphaned; facts with receipts from other files, and entities mentioned in other files' chunks, stay live. With "Show stale" on, the file, its stale facts and its orphaned entities are shown in the viewer, but never queried.
- Unchanged file: skipped, no cost.
- Report. Everything the sync added is highlighted in the graph, the same way a query's additions are.
- Connector lists items. Each item has a stable ID, a hierarchy path, raw bytes and metadata. A Jira ticket or a GitHub file is just another item, with a path such as jira/PROJ/PROJ-123.
- Hash check. Unchanged items are skipped. For a changed item, its source graph is rebuilt and older query enrichments built from it are flagged stale, not deleted.
- Parser registry, by file type.
- Text, markdown and code; PDF; DOCX; XLSX and CSV; PPTX; HTML; JSON and YAML
- Anything else: metadata only, with vision or transcription later for images and audio
- Chunking. Split along sections, since chunk quality now drives the similarity links: headings in Markdown, DOCX and HTML; detected headings in PDFs; one slide per chunk in PPTX; one table block per chunk in spreadsheets; one function or class per chunk in code. Only sections that are too long are split further by size, with a small overlap. Character offsets are kept.
- Cheap LLM pass per file.
- Produces a summary, keywords and entity mentions
- Entity resolution matches each mention against existing entities, by normalized name and then by embedding, before creating a new one
- Embeddings for chunks and file summaries go into the vector store, keyed by node IRI.
- Similarity links connect chunks, not whole files: chunks in different files whose similarity is 0.75 or higher. Two files count as related when any of their chunks are.
What counts as an entity. A specific, named thing that could appear in more than one file, so it can connect files. The types are Person, Organization, Project, Product, Technology, Event, Location, and Concept (only a named one, such as GDPR).
Not entities: generic nouns ("server", "price"), numbers, amounts and dates. Values become fact values later, at query time. Actions ("moving", "approved") become relations later.
Example: meeting notes saying "Met Priya from Acme about moving Phoenix to AWS before the Berlin offsite in March" yield Priya (Person), Acme (Organization), Phoenix (Project), AWS (Technology), Berlin offsite (Event) and Berlin (Location). "March" and "moving" are not extracted at ingest.
Mentions are recorded per chunk (chunk kg:mentions entity), each with its file. So every entity node can list all the chunks and files that mention it, and the inspector shows that list. Two files that mention the same entity are connected only through the entity, never directly.
How entity mentions are extracted. An LLM does it, because keyword search cannot tell which words are entities.
- One cheap call per file, or per chunk for large files. It returns JSON, such as [{"name": "Acme Corp", "type": "Organization", "aliases": ["Acme"]}]. Types are limited to the seed classes.
- Structured files skip the LLM. Code files use their parsed symbols, and spreadsheets use headers and key columns.
- Offline mode uses spaCy NER. It is cheaper, but it misses domain names such as project code names.
- Resolution decides whether a mention is a new node:
- Normalize the name (lowercase; drop suffixes such as Corp, Inc, GmbH). An exact match on the key reuses that node.
- Otherwise, compare name embeddings within the same type. Cosine 0.9 or higher reuses the node; borderline cases go to a short LLM check.
- Otherwise, create a new node. Aliases are stored as skos:altLabel.
How possiblyRelatedTo is established. No LLM is involved, only vectors. It catches files about the same topic even when they name no entity in common.
- Every chunk already has its embedding from step 6.
- For each chunk of a new or changed file, the vector store returns every chunk in other files at or above the threshold, with no fixed count. Chunks in the same file are not linked by default, since their file already ties them together; a setting turns that on, with its own threshold (0.75 by default). Those links are ordinary live links: shown in the viewer and read by chat queries like any other similarity link.
- A pair of chunks is linked when cosine similarity is at least 0.75 (tunable). Sharing entity mentions does not count toward the link: shared entities already connect files through the entity node, and two files can mention the same entity in unrelated contexts.
- The score is stored on the link.
The link only means the files are about similar things. A later question can upgrade it to a typed relation, such as kg:supersedes.

## Query flow
Every question either uses facts already in the graph or triggers a focused extraction that adds them, so repeated questions get cheaper over time.
Graph first, embeddings last. The agent first runs SPARQL written from what the graph holds about the question's entities, with no embeddings involved. Only when the graph cannot answer does it look for source text. That includes the first time a topic comes up: if the ontology has no terms for what is asked, or the question names an entity the graph doesn't have, the LLM reports "no matching terms" instead of guessing a query, and the agent goes straight to source text. Extraction then creates the missing entities, classes and properties, and the second SPARQL run uses them. Entity labels are used only to resolve IRIs for that SPARQL, never to pick chunks: a popular entity can appear in hundreds of chunks. When the graph cannot answer, embedding search over chunks decides what to read, and extraction creates any missing entities. The more questions are asked, the more often the first step is enough.
How the SPARQL query is formed, with no schema in the prompt.
- Extract the names ("Acme", "Phoenix") and type words ("contracts", "vendors") from the question.
- Match them to the graph. One small LLM check does it all. It gets the names and type words plus all live entity labels and all class labels, and returns the matching entities and classes. That covers exact spellings and different ones alike, such as "IBM" and "International Business Machines". No exact, normalized or embedding matching runs before it.
- No match: go straight to the source-text path (embedding search, then extraction).
- Describe the matches. For each matched entity, list the properties and links it actually has, up to 2 hops away (Acme → contract → annualCost). For each matched class, list the properties its instances use.
- Judge and write. The LLM picks the properties that fit the question and writes SPARQL using only those, with the matched IRIs. If none fit, the source-text path runs, and extraction adds the missing facts.
The LLM never chooses which named graphs to read; the backend adds them: data graphs only, never questions, meta or hidden items.
Only the matched entities are described, so the prompt stays small however large the graph grows. For hub entities with many properties, only those whose descriptions best match the question are kept.
Embedding fallback: which chunks are read.
- Seed chunks. Embedding search returns the top 3 chunks for the question. They may come from 1 to 3 files.
- Expand per file. For each distinct file among the seeds, take that file's top 5 chunks for the question, seeds included.
- Cap. That is at most 15 chunks, when the 3 seeds come from 3 different files. Both numbers are settings.
- Extract reads only these chunks. Each fact it returns carries a receipt for every chunk that states it, and only those. If 3 of the 15 chunks state a fact, it gets exactly 3 receipts, each verified by the quote check. The other chunks were read, but they are not sources for that fact.
No relevant data. Embedding search always returns some top chunks, even for an unrelated question, so two guards apply.
- Relevance floor. Seed chunks scoring below 0.5 (configurable) are dropped. If none remain, the answer is "No data about this in your knowledge base", and nothing is extracted.
- Grounded entities only. Extraction may create an entity only if it appears in a retrieved chunk, and the quote check enforces this. A name that appears only in the question, such as "Deloitte", is never created. If the chunks don't mention it, the answer says so.
- Classes follow from entities. A class needn't appear in the text; it is chosen for each grounded entity. Before creating an entity, the same LLM check used for matching compares it with all live entity labels, which catches "Acme Corporation" when "Acme Corp" exists. To type it, the LLM sees all class labels and descriptions and picks one of three: an existing class, a new subclass of one, or a new class. New classes are proposed, and existing ones are preferred.
The question is still logged, marked as answered with no data, which shows what users look for that the knowledge base lacks.
Facts first, then the answer. Extraction from the chunks always comes first. The answer is then built only from SPARQL results over the enriched graph and their receipts, never directly from chunk text. So every answer shown also proves that the new facts are stored and queryable. If the second SPARQL run still returns nothing, the agent retries once, this time giving the LLM the exact triples just inserted, so it cannot miss their IRIs, property names or datatypes. If that also fails, it says it couldn't answer and shows what it extracted for review. Resolution reuses existing entities and skips triples that already exist, so nothing is duplicated.
[diagram: query flow · one decision, extraction only when facts are missing]
The right-hand path runs only when facts are missing. Each run writes one new named graph, which the UI highlights and the reviewer can accept or reject.

## Worked example
Two files and one question show which parts ingest builds and which parts a query adds.
The files.
- Vendors/acme_contract.pdf: "Acme Corp will provide cloud hosting for Project Phoenix at €50,000 per year. Signed by Maria Lopez."
- Finance/budget_2026.xlsx: a row with Project Phoenix, cloud hosting, €50,000, owner Maria Lopez.
Step 1: ingest, before any question. Each file becomes a node with its chunks, a summary and the names it mentions. Nothing yet says how those names relate.
res:folder/Vendors  a kg:Folder ;  kg:contains res:file/acme_contract .
res:file/acme_contract  a kg:Document ;
    kg:summary "Hosting contract between Acme Corp and Project Phoenix" ;
    kg:hasChunk res:chunk/acme_contract-1 .
res:chunk/acme_contract-1  kg:content "Acme Corp will provide cloud hosting ..." ;
    kg:mentions res:ent/acme_corp, res:ent/project_phoenix, res:ent/maria_lopez .
res:ent/acme_corp  a kg:Organization ;  rdfs:label "Acme Corp" .
res:chunk/budget_2026-3  kg:mentions res:ent/project_phoenix, res:ent/maria_lopez .
res:chunk/acme_contract-1  kg:possiblyRelatedTo res:chunk/budget_2026-3 .   # similarity 0.81
The same triples as stored, each with its label. Every GRAPH block is one label from the Data model table:
GRAPH kg:graph/source/acme_contract {      # structure of acme_contract.pdf
  res:folder/Vendors  a kg:Folder ;  kg:contains res:file/acme_contract .
  res:file/acme_contract  a kg:Document ;  kg:hasChunk res:chunk/acme_contract-1 .
  res:chunk/acme_contract-1  kg:content "Acme Corp will provide cloud hosting ..." .
}

GRAPH kg:graph/ingest/acme_contract {      # what the ingest LLM read from it
  res:file/acme_contract  kg:summary "Hosting contract between Acme Corp and Project Phoenix" .
  res:chunk/acme_contract-1  kg:mentions res:ent/acme_corp, res:ent/project_phoenix, res:ent/maria_lopez .
  res:ent/acme_corp  a kg:Organization ;  rdfs:label "Acme Corp" .
}

GRAPH kg:graph/ingest/budget_2026 {
  res:chunk/budget_2026-3  kg:mentions res:ent/project_phoenix, res:ent/maria_lopez .
}

GRAPH kg:graph/similarity {                # from comparing embeddings
  res:chunk/acme_contract-1  kg:possiblyRelatedTo res:chunk/budget_2026-3 .   # score 0.81
}

GRAPH kg:graph/ontology {                  # the vocabulary itself
  kg:Organization  a owl:Class ;  kg:status "core" .
  kg:mentions      a owl:ObjectProperty ;  kg:status "core" .
}
Each chunk's embedding goes into the vector store, keyed by the chunk's IRI, such as res:chunk/acme_contract-1. That shared key is the bridge between vector search and the graph.
Step 2: a question arrives. "Who provides cloud hosting for Project Phoenix, and what does it cost?"
- Record. res:question/q1 a kg:Question goes into the questions graph.
- Try the graph. SPARQL asks whether anything already links a supplier to Project Phoenix. Nothing does, so the agent looks for source text.
- Find source chunks. Embedding search ranks the closest chunks: acme_contract-1 (0.88) and budget_2026-3 (0.74). It then adds each of those two files' top 5 chunks for the question, so at most 10 chunks are read.
- Extract new properties. The LLM reads only those chunks plus a few existing terms looked up on the fly, never the whole ontology: the properties already on entities named in those chunks, and any existing property whose name or description is close to what the LLM is about to create. No existing term fits "supplies hosting at a price", so it proposes a class kg:Contract and properties kg:supplier, kg:serves, kg:annualCost and kg:signedBy. They enter the ontology graph with status proposed. Every fact comes back with all its supporting quotes, so a fact stated in two chunks or files gets one receipt for each.
- Resolve nodes. Acme Corp, Project Phoenix and Maria Lopez match entities ingest already created, so nothing is duplicated. The contract is the only new node.
- Insert into a new named graph, with evidence and provenance:
GRAPH kg:graph/enrich/q1 {                 # facts added by question 1
  res:ent/acme_phoenix_contract  a kg:Contract ;
      kg:supplier res:ent/acme_corp ;
      kg:serves res:ent/project_phoenix ;
      kg:service "cloud hosting" ;
      kg:annualCost "50000"^^xsd:decimal ;  kg:currency "EUR" ;
      kg:signedBy res:ent/maria_lopez .
  res:stmt/1  a rdf:Statement ;  rdf:subject res:ent/acme_phoenix_contract ;
      rdf:predicate kg:annualCost ;  rdf:object "50000"^^xsd:decimal ;
      kg:evidence "at €50,000 per year" ;  kg:fromChunk res:chunk/acme_contract-1 .
}

GRAPH kg:graph/ontology {                  # new terms question 1 proposed
  kg:Contract    a owl:Class ;  kg:status "proposed" .
  kg:annualCost  a owl:DatatypeProperty ;  kg:status "proposed" .
}

GRAPH kg:graph/meta {                      # facts about the labels themselves
  kg:graph/enrich/q1  kg:triggeredBy res:question/q1 ;
      prov:wasDerivedFrom res:chunk/acme_contract-1 ;  kg:reviewStatus "unreviewed" .
}
- Query. The LLM writes SPARQL using the ontology terms:
SELECT ?supplier ?cost WHERE {
  ?c a kg:Contract ; kg:serves res:ent/project_phoenix ;
     kg:supplier ?s ; kg:annualCost ?cost .
  ?s rdfs:label ?supplier .
}
- Answer. "Acme Corp, €50,000 per year", citing acme_contract.pdf, with the budget row as support.
[diagram: worked example · graph after ingest, plus what one question added]
Step 3: the next question is cheaper. For "Which contracts did Maria Lopez sign?", the gap check finds kg:signedBy already in the graph. It skips extraction and answers with SPARQL alone.

## Swappable interfaces
Each dependency sits behind one small interface, and switching an implementation is a single .env setting.
Interface
 | Methods
 | Now
 | Later options
 | 
Source
 | list_items(), fetch(item)
 | Local folder
 | Jira, GitHub, Google Drive, Confluence
 | 
Parser
 | can_parse(item), parse(item)
 | One per file type
 | OCR, vision, audio transcription
 | 
LLMProvider
 | complete(messages, json_schema)
 | OpenAI, or any OpenAI-compatible URL
 | Anthropic, local models
 | 
EmbeddingProvider
 | embed(texts)
 | OpenAI
 | Local models
 | 
VectorStore
 | upsert, search, delete
 | Local NumPy file, no setup
 | LanceDB, Qdrant, pgvector
 | 
GraphStore
 | SPARQL query and update, quads
 | Oxigraph, embedded
 | Fuseki, GraphDB, Neptune
 | 
Example settings: LLM_PROVIDER=openai, LLM_MODEL=<model id>, LLM_REASONING_EFFORT=high, VECTOR_BACKEND=local. An offline mode, with heuristic summaries and hashed embeddings, runs with no API key for tests and demos.

## Web UI
The UI is a locally hosted web app with three panes, built so every new node and edge can be verified as it appears.
- Left, chat. Shows each step as it runs: routing, files read, new triples. Then the answer, its sources and a collapsible SPARQL panel.
- Center, graph (Cytoscape.js). Layers can be switched on and off: structure, mentions, similarity, enrichments. Nodes and edges added by the last query pulse in an accent color. Neighbors expand on click. A "Show stale" toggle, off by default, reveals stale, superseded, removed, orphaned and rejected items, greyed out. The toggle affects the viewer only. Chat queries never read those items, whatever the toggle says: the backend always filters them out.
- Right, inspector. Node details, triples and evidence quotes. An enrichments timeline lists each named graph with Accept and Reject, used by the user now and by the checker LLM later.
- Top bar. Connected sources, the Sync button with its preview and progress, a raw SPARQL console, and the developer toggle "Include questions". It only shows question nodes in the viewer; chat queries never read the questions or meta graphs. An "Auto-accept" toggle, on by default, accepts new facts, entities and ontology terms as soon as they pass the automatic checks; they are still highlighted and can be rejected later. Off: they wait in a review queue in the inspector, appear in the answer to the question that created them marked "pending review", and stay out of other answers until you accept them.

## Backfill and class refinement (phase 2)
Phase 2, not part of the first build. Queries fill a property only for the entities they touch; backfill fills it for the whole class, and class refinement splits a class when several properties consistently fit only part of it. Both run only when you start them; toggles can make them automatic later, off by default.
Backfill panel. One row per eligible property: one that has values on some instances of its class while others are still unchecked.
Column
 | Example
 | 
Class and property
 | Contract · annualCost
 | 
Coverage
 | 1 found, 0 not found, 39 unchecked
 | 
Estimated cost
 | 39 instances, about 45 LLM calls
 | 
Action
 | Backfill (opens a preview, then runs)
 | 
For each unchecked instance, a run reads the chunks that mention it, then does one of two things:
- Value found: adds the fact with its receipt.
- Not found: records "checked, not found" with a one-line reason, such as "NDA, no price". No NA fact is stored. Each reason is labeled either not applicable (an NDA has no price at all) or not stated (it should have a price, but the file doesn't give it).
Each run is logged as a kg:BackfillRun node in the meta graph, with:
- the class, property, triggering question and date
- found, not-found and ambiguous counts
- each instance's outcome (value and receipt, or reason)
- a readable summary
Class refinement panel. It shows, per class, how many of its properties have been backfilled out of the total (for example 2 of 7), with each run's coverage. There is no fixed minimum: you judge whether there is enough evidence before asking for a split. It looks for groups of instances that differ consistently across those properties, and it counts only "not applicable" outcomes: a value that is merely not stated never drives a split. It may also conclude that no split is warranted. "Suggest subclasses" asks an LLM to read the run logs and propose a split, such as ServiceContract and EmploymentContract, both subClassOf Contract. The proposal lists which instances go where and which properties move. You edit, accept or reject it. On accept, the new classes are created, the instances are retyped, and each property that applies to only one subclass moves its domain there. Questions about all Contracts still work through the superclass.
New and changed files. The logic doesn't change. Sync's entity re-check keeps existing facts current. New instances, such as a contract from a new file, arrive unchecked, so the panel shows them as eligible again, and a backfill costs only those.

## Checker LLM (phase 2)
The checker reviews what the agent added and only ever writes review triples; it never deletes.
- Ontology cleanup. Merges synonym properties and duplicate entities with owl:equivalentProperty and owl:sameAs.
- Fact checking. Validates each extracted fact against its evidence quote.
- Promotion. Moves good proposed terms to accepted, guided by SHACL shapes.
- Retirement. Suggests deprecating terms that have been unused for a long time, or were merged into a synonym (owl:deprecated). You confirm. Nothing is retired automatically, and terms are never hard-deleted, so old facts stay readable.

## Scaling path
The embedded setup handles tens of thousands of documents; each later step swaps one component.
- Embedded start. Oxigraph and a local vector file.
- Job queue for ingest. An in-process thread pool first, then a worker queue such as Arq or Celery.
- Server stores. A server triple store and a server vector DB.
- Incremental sync. Jira and GitHub connectors join the same manual Sync button, fetching only items changed since the last sync.
- Access control per source. Needed at organization scale. Named graphs make it natural: queries filter to the graphs a user may see.

## Stack and repo layout
Python runs on 3.12 in a project-local .venv managed by uv, and Node packages stay in a local node_modules, so nothing touches system libraries.
Part
 | Choice
 | 
Backend
 | Python 3.12, FastAPI
 | 
Graph store
 | pyoxigraph (embedded, SPARQL 1.1, named graphs)
 | 
Validation
 | pySHACL
 | 
LLM and embeddings
 | openai SDK behind the provider interfaces
 | 
Parsers
 | pypdf, python-docx, openpyxl, python-pptx
 | 
Frontend
 | React, Vite, Cytoscape.js
 | 
backend/app/{connectors,parsers,llm,embeddings,vectorstore,graph,ingest,agent,api}
frontend/src/{chat,graph,inspector}
knowledge_base/   your folder, or point KB_DIR anywhere
data/             graph store and vectors, git-ignored
Build order: folder ingest with summaries and embeddings, then the graph viewer, then chat over file nodes, then lazy extraction into highlighted named graphs, then, in phase 2, the checker LLM, backfill and class refinement.

## Limitations and usage guidelines
The system cannot catch every case on its own, so these limits are known up front, and users get a few simple rules that keep the graph accurate.
Known limitations.
Limitation
 | What happens
 | Mitigation
 | 
Lazy extraction
 | A fact exists only once some question needed it
 | Answers fall back to chunk text; the next question adds the fact
 | 
Renamed versions
 | A new version saved under a new name looks like a new file
 | User marks it as a new version of the old file in the UI
 | 
Conflicting values
 | Two sources state different values, such as two prices
 | Different files: both facts stay live, linked as conflicting, and answers show both with sources until the wrong file is fixed. A new version of the same file: the old fact is superseded
 | 
Missing dates
 | Without an effective date, "newer" means the file's modified time
 | Ask for dates in documents (see the guidelines)
 | 
Entity resolution errors
 | Two different companies merged, or one company split in two
 | Inspector shows merges; the user or checker splits or joins nodes
 | 
Ontology synonyms
 | worksAt and employedBy coexist until merged
 | Checker merges them with owl:equivalentProperty
 | 
Misread facts
 | The quote check catches invented quotes, not a real quote misread
 | Evidence shown on every edge; review of highlighted additions
 | 
Hard-to-parse files
 | Scanned PDFs, images and complex tables lose content
 | OCR and vision parsers later; prefer text formats
 | 
Re-run cost
 | Files touched by many questions cost more to re-sync
 | The Sync preview shows the cost before anything runs
 | 
Viewer scale
 | Tens of thousands of nodes cannot be drawn at once
 | Layer filters and expand-on-click
 | 
Data leaves the machine
 | File text is sent to the LLM provider
 | Swap in a local LLM for sensitive sources
 | 
Guidelines for people adding files.
- Update a file in place for a new version. Don't save a copy under a new name; if you must, mark it as a new version in the UI.
- Delete obsolete copies rather than keeping duplicates side by side.
- Use meaningful folders and file names. The folder hierarchy becomes the base of the graph.
- Put dates in documents, such as "effective from 1 March 2026", so the newest fact wins correctly.
- Prefer text formats (DOCX, Markdown, text-based PDF) over scans.
- Sync after a batch of changes, not after every small edit.
- Review what each query and sync adds, and reject wrong additions.

## Open decisions
Five decisions are left before building. Set the status, and write your answer in the last column.
Decision
 | Recommendation
 | Status
 | Your answer
 | 
Exact LLM model ID ("Luna" is not a model ID I recognize)
 | Use whatever ID your OpenAI key exposes, with reasoning_effort=high
 | Changed
 | make it like an OpenAI API endpoint and keep it in the .in file. Also, the reasoning effort: keep it in the .in file. The model name also in the .in file.
- the URL
- base URL
- OpenAI API endpoint
- the reasoning effort
- this model ID
 Just put it in the .in file. I will put this
 | 
Where full content lives
 | Full text on Chunk nodes; File node keeps the summary and can rebuild the content from its chunks
 | Changed
 |  file note keeps the summary and can rebuild from the content from its chunk 
 | 
Ontology seed
 | Generic seed (the classes above), extended per domain later
 | Agreed
 |  | 
Frontend build
 | React and Vite, rather than one static page served by FastAPI
 | Open
 |  using whatever you want is the best 
 | 
When enrichments count toward answers
 | Use them right away, shown with an "unreviewed" badge until accepted
 | Changed
 |  don't give any badge if the toggle is on, like this. Auto-accept toggle is on, then automatically the graph is extended. Obviously, the UI shows which are the new facts, nodes, or links that are created, and when we query and it is using any fact, that should also be highlighted 
 | 
