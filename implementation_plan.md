# Phase 2 — Advanced RAG: Detailed Implementation Plan

## What This Achieves

Phase 2 upgrades the retrieval pipeline from a naive cosine-similarity-only search to a 3-stage hybrid pipeline:
**Structure-aware chunking → BM25 + Vector hybrid retrieval → Cross-encoder reranking → RAGAS evaluation**

All changes are anchored to specific, measured Phase 1 failures. No feature exists here unless it traces back to the Phase 1 eval table.

| Phase 1 Failure | Target | Fix |
|---|---|---|
| `paraphrased` Top-1 = 12.5% | >75% | Cross-encoder reranker |
| Billing/idempotency swap (eval_001 ↔ eval_019) | 0 affected | Cross-encoder reranker |
| API Gateway attractor (4 queries) | 0 affected | Cross-encoder reranker |
| eval_022 `clear` miss ("stale data" ≠ "read replica") | Top-5 = 100% | BM25 hybrid |
| Timeline lists split mid-list | Structural fidelity | Header-first chunking |
| No multi-dimensional quality metric | RAGAS scores | RAGAS integration |

---

## Codebase Analysis: What Exists, What Changes, What's New

### Current State (Phase 1 Baseline)

```
services/embedder.py        → RecursiveCharacterTextSplitter (paragraph-first, NOT section-aware)
services/ingestion.py       → _ingest_postmortem_chunks() calls chunk_text() naively
                              section_type=None hardcoded ("Phase 2 fills this in" comment exists)
services/retrieval.py       → vector-only retrieve_top_k(db, query, k=5)
routers/query.py            → calls retrieve_top_k() directly, no reranking step
scripts/run_eval.py         → title-substring matching, calls retrieve_top_k()
requirements.txt            → NO rank_bm25, NO sentence-transformers cross-encoder support
models/db_models.py         → Chunk.section_type nullable (already planned for Phase 2)
```

### Key Observations From the Code

1. **`services/embedder.py` comment** already says "Phase 2 upgrade: Structure-aware chunking along markdown headers" — the plan matches what the code expects.
2. **`services/ingestion.py` L136-137**: `section_type=None` with explicit comment "Phase 2 structure-aware chunking fills this in" — the DB schema is already ready, no migration needed.
3. **`services/retrieval.py` L7-10**: Comments explicitly document the Phase 2 additions (`BM25`, `cross-encoder`). The plan is to extend or parallel this file.
4. **`models/db_models.py` L63-65**: `section_type` is already in the `Chunk` table as `nullable`. **No schema migration required.**
5. **`scripts/run_eval.py`**: Uses title-substring matching (acknowledged as lenient — "Phase 2 will switch to exact incident_id matching"). Plan must address this.
6. **Postmortem template**: The actual files use headers **different from** what `postmortem_template.md` says. The template says `## Timeline`, `## Root Cause`, `## Resolution`, `## Related Services/Errors` — but the actual redis-fail-open postmortem uses `## Date`, `## Authors`, `## Status`, `## Summary`, `## Impact`, `## Root Cause`, `## Trigger`, `## Resolution`, `## Detection`, `## Timeline`, `## Action Items`, `## Lessons Learned`. This is a **critical discrepancy** that the chunker regex must handle.
7. **The eval_set.json** has `expected_source_doc` as title strings. The current eval uses title-substring matching — Phase 2 can continue using this approach (no ID-based matching is required for Phase 2 to work).
8. **`sentence-transformers` is already in requirements.txt** — this is the same library used for `all-MiniLM-L6-v2` and also provides cross-encoder support via `CrossEncoder`. No new library needed for the reranker, just a new model class.

---

## Open Questions

> [!IMPORTANT]
> **Critical: Postmortem header mismatch.** The `postmortem_template.md` and `phase2_plan.md` list expected headers as `Summary`, `Timeline`, `Root Cause`, `Resolution`, `Related Services/Errors`, `Detection`, `Action Items`, `Lessons Learned`. But real postmortems in `data/postmortems/` use a superset: `Date`, `Authors`, `Status`, `Summary`, `Impact`, `Root Cause`, `Trigger`, `Resolution`, `Detection`, `Timeline`, `Action Items`, `Lessons Learned`. The chunker regex must match all headers that appear in real files, not just the template's subset. A linter must flag any unrecognised header at ingestion time rather than silently falling back to naive splitting.

> [!IMPORTANT]
> **Re-seeding required.** Phase 2 changes the chunking logic. All existing chunks in the DB were produced by Phase 1's `RecursiveCharacterTextSplitter`. To get Phase 2 chunks with correct `section_type` values, the corpus must be dropped and re-seeded. The plan must include a re-seed step before running the Phase 2 eval.

> [!WARNING]
> **Eval script title matching**: `run_eval.py` matches by title substring. This is fine for Phase 2 — do NOT change matching logic in the Phase 2 eval pass. The goal is apples-to-apples comparison with Phase 1. Only change the retrieval pipeline under the same scoring logic.

---

## Proposed Changes

### Component 1: Dependencies

---

#### [MODIFY] [requirements.txt](file:///e:/Projects/AI-Incident-RAG/requirements.txt)

Add `rank_bm25` for in-memory BM25 search. `sentence-transformers` (already present) also provides `CrossEncoder` — no separate cross-encoder library needed.

```diff
 sentence-transformers
+rank-bm25
 langchain
```

**Why `rank_bm25` and not Postgres FTS:** At 44–66 chunks (22 postmortems × 2–3 chunks each under structure-aware chunking, potentially more sections), the corpus fits trivially in RAM. Loading once at startup costs <1ms per query. Postgres `tsvector`/`GIN` index would require a schema migration, a new column, and a `to_tsvector()` trigger — all justified at 1,000+ chunks, not at 66. This explicitly mirrors the `ivfflat` deferral logic from Phase 1.

---

### Component 2: Structure-Aware Chunking

---

#### [MODIFY] [services/embedder.py](file:///e:/Projects/AI-Incident-RAG/services/embedder.py)

**What changes:** Add a new `chunk_text_by_headers()` function that splits on `##` section headers first. The existing `chunk_text()` function stays as-is — it becomes the fallback for oversized sections and is still used by the test suite.

**Header set (from actual postmortem files, not just the template):**
```
Date, Authors, Status, Summary, Impact, Root Cause, Trigger, Resolution,
Detection, Timeline, Action Items, Lessons Learned, Related Services/Errors
```

**Implementation approach:**

```python
import re

CANONICAL_HEADERS = {
    "date", "authors", "status", "summary", "impact",
    "root cause", "trigger", "resolution", "detection",
    "timeline", "action items", "lessons learned", "related services/errors"
}

# Maps header text → section_type value stored in DB
HEADER_TO_SECTION_TYPE = {
    "timeline":                  "timeline",
    "root cause":                "root_cause",
    "resolution":                "resolution",
    "related services/errors":   "related_errors",
    "summary":                   "summary",
    "impact":                    "impact",
    "detection":                 "detection",
    "action items":              "action_items",
    "lessons learned":           "lessons_learned",
    "trigger":                   "trigger",
    "date":                      "metadata",
    "authors":                   "metadata",
    "status":                    "metadata",
}

# Regex: matches "## Header Text" case-insensitively, whitespace-tolerant
_HEADER_RE = re.compile(r'^##\s+(.+)$', re.MULTILINE | re.IGNORECASE)

MAX_SECTION_TOKENS = 500   # ~2000 chars — same as Phase 1 chunk budget

def chunk_text_by_headers(text: str) -> list[dict]:
    """
    Split postmortem by ## headers. Returns list of:
        {"text": str, "section_type": str | None}
    Falls back to RecursiveCharacterTextSplitter within any oversized section.
    Logs a WARNING (does not raise) for any unrecognised header.
    """
    ...
```

**Why return dicts not strings:** The `section_type` must travel alongside the text through to the DB insert. Returning a plain `list[str]` (as `chunk_text()` does) would require a parallel list of section types, which is error-prone. A list of `{"text", "section_type"}` dicts keeps them coupled.

**Fallback contract:** If a section exceeds `MAX_SECTION_TOKENS * 4` chars (~2000 chars), split it with the existing `_splitter` from `RecursiveCharacterTextSplitter`. All sub-chunks inherit the parent section's `section_type`. This handles long `Timeline` sections (the specific failure case mentioned in the plan).

**Linter:** If zero `##` headers match in a document, emit a `logging.warning(...)` with the incident title. Do NOT raise — the system should degrade gracefully to naive chunking, but the warning must be catchable in logs.

---

#### [MODIFY] [services/ingestion.py](file:///e:/Projects/AI-Incident-RAG/services/ingestion.py)

**What changes:** `_ingest_postmortem_chunks()` must call `chunk_text_by_headers()` instead of `chunk_text()`, and populate `section_type` from the returned dicts.

**Before (Phase 1):**
```python
def _ingest_postmortem_chunks(db, incident):
    chunks = chunk_text(incident.postmortem_body)          # returns list[str]
    vectors = embed_texts(chunks)
    for idx, (text, vector) in enumerate(zip(chunks, vectors)):
        db.add(Chunk(
            ...,
            section_type=None,   # hardcoded
            ...
        ))
```

**After (Phase 2):**
```python
def _ingest_postmortem_chunks(db, incident):
    chunk_dicts = chunk_text_by_headers(incident.postmortem_body)  # list[dict]
    texts = [c["text"] for c in chunk_dicts]
    vectors = embed_texts(texts)
    for idx, (chunk_dict, vector) in enumerate(zip(chunk_dicts, vectors)):
        db.add(Chunk(
            ...,
            section_type=chunk_dict["section_type"],   # populated from header
            ...
        ))
```

**No transaction changes needed.** The atomic commit structure stays identical.

---

### Component 3: BM25 Hybrid Retrieval

---

#### [NEW] [services/bm25_index.py](file:///e:/Projects/AI-Incident-RAG/services/bm25_index.py)

A module-level singleton that loads the BM25 corpus once at startup and provides search.

**Design:**

```python
"""
services/bm25_index.py — In-memory BM25 index over all postmortem chunks.

Loaded once at FastAPI startup. Corpus is small (~44-66 chunks) — fits
trivially in memory. No Postgres full-text search (tsvector) needed at
this corpus size; see phase2_plan.md Section 2 for the scaling boundary.

Usage:
    from services.bm25_index import BM25Index
    bm25 = BM25Index(db)   # build from DB
    hits = bm25.search(query, k=20)  # returns list[dict] same shape as vector results
"""
from rank_bm25 import BM25Okapi
from sqlalchemy.orm import Session
from models.db_models import Chunk

class BM25Index:
    def __init__(self, db: Session):
        self._chunks = db.query(Chunk).all()
        tokenized = [self._tokenize(c.chunk_text) for c in self._chunks]
        self._bm25 = BM25Okapi(tokenized)

    def _tokenize(self, text: str) -> list[str]:
        # Lowercase, split on whitespace and punctuation.
        # Preserve service names like api_gateway intact — do NOT split on _.
        # This is the BM25 term normalization decision from phase2_plan.md Section 2.
        import re
        return re.findall(r'\b[\w_]+\b', text.lower())

    def search(self, query: str, k: int = 20) -> list[dict]:
        tokenized_query = self._tokenize(query)
        scores = self._bm25.get_scores(tokenized_query)
        top_indices = sorted(range(len(scores)), key=lambda i: -scores[i])[:k]
        results = []
        for i in top_indices:
            if scores[i] > 0:   # only include chunks with non-zero BM25 score
                chunk = self._chunks[i]
                results.append({
                    "chunk_id": str(chunk.id),
                    "incident_id": str(chunk.incident_id),
                    "chunk_text": chunk.chunk_text,
                    "chunk_index": chunk.chunk_index,
                })
        return results
```

**Key tokenization decision:** `re.findall(r'\b[\w_]+\b', text.lower())` treats `api_gateway` as one token, not two (`api` + `gateway`). This is explicitly required by `phase2_plan.md` Section 2 edge cases: "Service names like `api_gateway` need consistent tokenization."

**Why filter `scores[i] > 0`:** BM25 scores of exactly 0 mean zero term overlap. Including them would inflate the candidate pool with irrelevant chunks, making the reranker's job harder. The phase2_plan.md edge case "empty result from either retriever" is handled gracefully — if BM25 returns zero hits (all scores = 0), the pipeline proceeds on vector hits alone.

**Startup loading:** The `BM25Index` should be constructed once and cached as an app-level dependency, not rebuilt per request. The plan is to use a FastAPI `lifespan` event or a module-level singleton initialized on first request.

---

#### [MODIFY] [services/retrieval.py](file:///e:/Projects/AI-Incident-RAG/services/retrieval.py)

**What changes:** Add `retrieve_hybrid()` — the Phase 2 entry point — alongside the existing `retrieve_top_k()` which stays untouched for Phase 1 baseline comparison and test isolation.

```python
def retrieve_hybrid(db: Session, query: str, bm25_index: BM25Index, k: int = 20) -> list[dict]:
    """
    Phase 2: BM25 + vector union, dedup by chunk_id.
    Returns raw candidate pool (up to 40 chunks) for the reranker.
    """
    vector_hits = _retrieve_vector(db, query, k=k)        # new private fn
    bm25_hits   = bm25_index.search(query, k=k)
    
    # Union + dedup by chunk_id — NOT by incident_id.
    # Two chunks from the same incident can independently appear (e.g. Root Cause
    # via vector, Timeline via BM25 keyword). Collapsing to one per incident would
    # throw away the reranker's ability to judge both independently.
    seen = set()
    candidates = []
    for hit in vector_hits + bm25_hits:
        chunk_id = hit["chunk_id"]
        if chunk_id not in seen:
            seen.add(chunk_id)
            candidates.append(hit)
    return candidates
```

**Why no RRF:** `phase2_plan.md` Section 2 explicitly rejects RRF: "the reranker already normalizes onto one scale — RRF is redundant machinery." The reranker (next component) scores all candidates on a single consistent scale regardless of which retriever surfaced them.

**Return shape change:** Phase 1's `retrieve_top_k()` returns `[{"incident_id", "chunk_text", "chunk_index"}]`. Phase 2 needs `chunk_id` for deduplication. `retrieve_hybrid()` adds `chunk_id` to the dict. The reranker and router must use this new shape.

---

### Component 4: Cross-Encoder Reranker

---

#### [NEW] [services/reranker.py](file:///e:/Projects/AI-Incident-RAG/services/reranker.py)

```python
"""
services/reranker.py — Cross-encoder reranking of hybrid retrieval candidates.

Model: cross-encoder/ms-marco-MiniLM-L-6-v2
  - Purpose-built for passage relevance ranking (not a general-purpose model)
  - CPU-friendly, ~65MB, loads once at startup
  - Deterministic scoring (unlike bi-encoder cosine at boundary cases)
  - Scores query+document jointly — can distinguish "Redis failed during spike"
    from "idempotency key expired after 72 hours" even when both embeddings
    land near each other in vector space.

Latency note: benchmark at pool-size 40 (worst case) before declaring this
within budget. See phase2_plan.md Section 3 open questions.
"""
from sentence_transformers import CrossEncoder

_reranker = CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2")

def rerank(query: str, candidates: list[dict], top_k: int = 5) -> list[dict]:
    """
    Score (query, chunk_text) pairs and return top_k by descending relevance score.
    candidates: list of dicts with at least {"chunk_text": str, ...}
    Returns the same dicts, sorted by reranker score, with "reranker_score" added.
    """
    if not candidates:
        return []
    pairs = [(query, c["chunk_text"]) for c in candidates]
    scores = _reranker.predict(pairs)
    ranked = sorted(
        zip(candidates, scores),
        key=lambda x: -x[1]
    )
    return [
        {**c, "reranker_score": float(score)}
        for c, score in ranked[:top_k]
    ]
```

**Why `CrossEncoder` not `SentenceTransformer`:** The existing `_embedding_model` in `embedder.py` uses `SentenceTransformer` (bi-encoder). `CrossEncoder` from the same `sentence-transformers` library takes a `(query, doc)` pair and returns a single relevance score — this is the joint-attention architecture the plan requires. No new library, just a new model and class.

**Why this model:** `cross-encoder/ms-marco-MiniLM-L-6-v2` is the standard, purpose-built passage reranking model cited explicitly in `phase2_plan.md`. It's trained on MS-MARCO question-passage pairs for relevance ranking — exactly this use case.

**Model loading:** `_reranker = CrossEncoder(...)` at module level loads once at startup. Same pattern as `_embedding_model` in `embedder.py`. First load downloads ~65MB to HuggingFace cache.

---

### Component 5: Query Router Update

---

#### [MODIFY] [routers/query.py](file:///e:/Projects/AI-Incident-RAG/routers/query.py)

**What changes:** The `POST /query` endpoint must use the new hybrid + rerank pipeline instead of the Phase 1 `retrieve_top_k()`.

**Challenge: BM25 index initialization.** The BM25 index must be built from the DB at startup (or on first request) and reused across requests. Options:

- **Option A (Recommended):** Use FastAPI `lifespan` to build the BM25 index once and store it in `app.state`. The endpoint receives it via `request.app.state.bm25_index`.
- **Option B:** Module-level singleton with lazy init on first request. Simpler but not thread-safe without a lock.

The recommended approach (Option A) uses FastAPI's built-in pattern:

```python
# main.py addition
from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: build BM25 index
    db = SessionLocal()
    try:
        app.state.bm25_index = BM25Index(db)
    finally:
        db.close()
    yield
    # Shutdown: nothing to clean up

app = FastAPI(..., lifespan=lifespan)
```

**Updated router:**

```python
@router.post("/query", response_model=QueryResponse)
def query_incidents(request: Request, payload: QueryRequest, db: Session = Depends(get_db)):
    bm25_index = request.app.state.bm25_index
    
    # Phase 2: hybrid retrieval → rerank
    candidates = retrieve_hybrid(db, payload.query, bm25_index, k=20)
    reranked = rerank(payload.query, candidates, top_k=payload.k)
    
    prompt = build_query_prompt(payload.query, reranked)
    answer = generate(prompt, role=Role.RUNTIME, system=INVESTIGATOR_SYSTEM_PROMPT)
    
    return QueryResponse(
        answer=answer,
        cited_incidents=list({c["incident_id"] for c in reranked}),
    )
```

**Schema impact:** `QueryRequest` and `QueryResponse` in `models/schemas.py` need no changes — `k` still controls top-k for final output, and `cited_incidents` is still a list of UUIDs. The `reranker_score` field is internal only, not exposed in the API response.

---

#### [MODIFY] [main.py](file:///e:/Projects/AI-Incident-RAG/main.py)

Add `lifespan` for BM25 index initialization. This is a structural change to `main.py` (adding the lifespan context manager and `app.state.bm25_index`).

---

### Component 6: Evaluation Pipeline

---

#### [NEW] [scripts/run_eval_phase2.py](file:///e:/Projects/AI-Incident-RAG/scripts/run_eval_phase2.py)

A **new file**, not a modification of `run_eval.py`. The Phase 1 eval script must remain unchanged for baseline comparison purposes.

**Why new file instead of modifying `run_eval.py`:**
- `phase2_plan.md` Section 6, step 4: "Re-run the Phase 1 eval script (unmodified scoring logic, new pipeline underneath) to get an apples-to-apples before/after comparison using the same measurement tool."
- This means the Phase 2 eval should use the Phase 1 eval script after re-seeding. The new file is for the RAGAS evaluation (Phase 5 of the sequencing plan).

**Actually, two scripts are needed:**

1. **`scripts/run_eval_phase2.py`**: Same scoring logic as `run_eval.py` but calls `retrieve_hybrid()` + `rerank()` instead of `retrieve_top_k()`. This produces the Phase 2 top-k accuracy numbers for apples-to-apples comparison. Also adds latency measurement (benchmarks reranker at candidate-pool-size 40).

2. **`scripts/run_ragas_eval.py`**: RAGAS integration. Runs the full pipeline (retrieval + generation), collects `(question, answer, contexts, ground_truth)` tuples, calls RAGAS with `gpt-4o-mini` as judge. Only on `clear` + `paraphrased` tiers, not `insufficient_evidence`.

---

#### [NEW] [scripts/run_ragas_eval.py](file:///e:/Projects/AI-Incident-RAG/scripts/run_ragas_eval.py)

RAGAS integration. Key decisions from `phase2_plan.md` Section 5:

- **Metrics:** `faithfulness`, `answer_relevancy`, `context_precision`, `context_recall`
- **Judge:** `gpt-4o-mini` (already configured in `services/llm.py` as `Role.JUDGE`)
- **Data shape:** RAGAS expects a HuggingFace `Dataset` with `question`, `answer`, `contexts`, `ground_truth` columns
- **Scope:** `clear` + `paraphrased` tiers only — `insufficient_evidence` excluded (same vacuous-metric logic as Phase 1)

```python
# Pseudocode for the conversion layer:
ragas_rows = []
for item in scored_items:
    retrieved = retrieve_hybrid(db, item["query"], bm25_index, k=20)
    reranked = rerank(item["query"], retrieved, top_k=5)
    answer = generate(build_query_prompt(item["query"], reranked), role=Role.RUNTIME, ...)
    
    ragas_rows.append({
        "question": item["query"],
        "answer": answer,
        "contexts": [c["chunk_text"] for c in reranked],   # ordered by reranker rank
        "ground_truth": item["expected_source_doc"],        # title used as proxy ground truth
    })
```

**Important:** `ground_truth` in the eval_set is currently a **title string** (`"Billing double-charge — Redis fail-open"`), not a natural-language answer. RAGAS's `context_recall` metric expects a reference answer, not a document title. This will need either:
- A reference answer written for each query (2-3 extra days as noted in `phase2_plan.md` Section 5)
- Or using the postmortem body's `Root Cause` section as the ground truth answer (automatable)

The recommended approach: extract the `## Root Cause` section from each postmortem as the `ground_truth` answer text. This is automatable and more faithful than a document title.

> [!IMPORTANT]
> **Budget tracking:** RAGAS with `gpt-4o-mini` at 30 queries × 4 metrics costs roughly $0.10–0.50 per run. Track actual token spend on the first run. Run RAGAS twice on unchanged output before reporting a headline number (same nondeterminism discipline as Phase 1).

---

### Component 7: Tests

---

#### [NEW] [tests/test_phase2.py](file:///e:/Projects/AI-Incident-RAG/tests/test_phase2.py)

New test file for Phase 2 components. The Phase 1 tests in `test_phase1.py` must continue to pass — they test the embedding model, chunk creation, and `retrieve_top_k()`, none of which are removed in Phase 2.

**Tests to add:**

```python
# 1. Header-aware chunking produces expected section types
def test_chunk_by_headers_produces_section_types():
    chunks = chunk_text_by_headers(SAMPLE_POSTMORTEM)
    section_types = {c["section_type"] for c in chunks}
    assert "root_cause" in section_types
    assert "timeline" in section_types
    assert "resolution" in section_types

# 2. All real postmortems match at least one canonical header (regression guard)
def test_all_postmortems_match_headers():
    # Reads all .md files from data/postmortems/, asserts chunk_text_by_headers
    # returns >0 header-split chunks (not a fallback to naive split)
    for md_path in Path("data/postmortems").glob("*.md"):
        chunks = chunk_text_by_headers(md_path.read_text())
        # At least one chunk must have a non-None section_type
        assert any(c["section_type"] is not None for c in chunks)

# 3. BM25 finds "read replica" when query says "stale data" (the eval_022 fix)
def test_bm25_finds_exact_term_stale_data(db_session):
    create_incident(db=db_session, ..., postmortem_body=READ_REPLICA_POSTMORTEM, ...)
    idx = BM25Index(db_session)
    hits = idx.search("user_service returning old account states stale data", k=5)
    assert any("replica" in h["chunk_text"].lower() for h in hits)

# 4. Hybrid retrieval union deduplicates by chunk_id, not incident_id
def test_hybrid_deduplication_by_chunk_id(db_session):
    # Same chunk should not appear twice even if BM25 and vector both return it
    ...

# 5. Reranker returns top_k results with reranker_score
def test_reranker_returns_ranked_results():
    candidates = [{"chunk_text": "...", "chunk_id": "...", "incident_id": "..."}]
    results = rerank("test query", candidates, top_k=1)
    assert len(results) == 1
    assert "reranker_score" in results[0]

# 6. Reranker correctly separates billing/idempotency confusion patterns
def test_reranker_separates_billing_idempotency_swap(db_session):
    # Insert both postmortems, run eval_001 and eval_019 queries,
    # assert correct doc is ranked #1 for each.
    ...
```

---

## Re-seeding: Required Before Phase 2 Eval

The existing DB chunks were created by Phase 1's naive chunker. Phase 2 eval numbers must use Phase 2 chunks (with `section_type` populated).

**Steps:**

```bash
# 1. Drop existing chunks (not incidents — they can stay)
psql -U postgres incident_investigator -c "TRUNCATE chunks RESTART IDENTITY CASCADE;"
# Note: CASCADE also truncates nothing else since chunks has no dependents in the schema.
# Incidents and logs are unaffected.

# 2. Re-seed with new chunking logic
python scripts/seed_incidents.py
# This calls create_incident() → _ingest_postmortem_chunks() → chunk_text_by_headers()
```

Wait — `TRUNCATE chunks CASCADE` would actually be wrong here since we're keeping incidents. Better approach: delete chunks only, then re-run ingestion only for the chunking step. **Actually**, `create_incident()` is atomic and creates the incident row too — running it a second time would create duplicate incidents. The correct approach is:

**Option: Reseed by dropping ALL data and re-running seed script.**
```bash
psql -U postgres incident_investigator -c "TRUNCATE incidents RESTART IDENTITY CASCADE;"
python scripts/seed_incidents.py
```
This is safe — the seed script is idempotent in the sense that it always creates a consistent state from the source files.

> [!WARNING]
> Re-seeding drops all existing incident UUIDs. If any external system (dashboards, saved links) references incident IDs, those will break. For this project (solo dev, no external consumers), this is acceptable.

---

## Implementation Sequencing (from phase2_plan.md Section 6)

The order is non-negotiable — each step must be measured against a stable baseline before adding the next:

```
Step 1 ─── Structure-aware chunking
           ↓ Re-seed, then run run_eval.py UNCHANGED
           ↓ Record chunking-only effect (isolates from BM25/reranker)

Step 2 ─── BM25 + hybrid fusion (no reranker yet)
           ↓ Run run_eval_phase2.py with k=20 hybrid pool, no reranking
           ↓ Confirm eval_022 (stale data) now appears in top-5

Step 3 ─── Cross-encoder reranker
           ↓ Run run_eval_phase2.py full pipeline
           ↓ Benchmark latency at pool-size 40
           ↓ Report billing/idempotency swap status and API gateway attractor status

Step 4 ─── RAGAS integration
           ↓ Only after retrieval pipeline is stable
           ↓ Run run_ragas_eval.py twice, report range not single point
           ↓ Track token spend
```

---

## Files Summary

| Action | File | Reason |
|---|---|---|
| MODIFY | `requirements.txt` | Add `rank-bm25` |
| MODIFY | `services/embedder.py` | Add `chunk_text_by_headers()` |
| MODIFY | `services/ingestion.py` | Call `chunk_text_by_headers()`, populate `section_type` |
| NEW | `services/bm25_index.py` | In-memory BM25 corpus index |
| MODIFY | `services/retrieval.py` | Add `retrieve_hybrid()` alongside existing `retrieve_top_k()` |
| NEW | `services/reranker.py` | Cross-encoder scoring |
| MODIFY | `routers/query.py` | Use hybrid + rerank pipeline |
| MODIFY | `main.py` | Add `lifespan` for BM25 index init at startup |
| NEW | `scripts/run_eval_phase2.py` | Phase 2 top-k accuracy eval (apples-to-apples with Phase 1) |
| NEW | `scripts/run_ragas_eval.py` | RAGAS multi-dimensional eval |
| NEW | `tests/test_phase2.py` | Unit + integration tests for Phase 2 components |
| NO CHANGE | `models/db_models.py` | `section_type` already nullable — no migration |
| NO CHANGE | `models/schemas.py` | API shape unchanged |
| NO CHANGE | `scripts/run_eval.py` | Phase 1 baseline — intentionally untouched |
| NO CHANGE | `tests/test_phase1.py` | Must still pass — no regressions |
| NO CHANGE | `db/database.py` | No schema changes |

---

## Verification Plan

### Automated Tests
```bash
# Phase 1 tests must still pass (no regressions)
pytest tests/test_phase1.py -v

# Phase 2 tests
pytest tests/test_phase2.py -v
```

### Retrieval Accuracy (Apples-to-Apples)
```bash
# After re-seeding with Phase 2 chunking:
python scripts/run_eval.py                # Phase 1 scoring logic, Phase 2 pipeline
python scripts/run_eval_phase2.py        # Phase 2 pipeline + latency benchmark
```

**Targets:**
| Metric | Phase 1 | Phase 2 Target |
|---|---|---|
| Top-5 Accuracy | 96–97% | 100% |
| Top-1 Accuracy | 60.0% | >85% |
| Paraphrased Top-1 | 12.5% | >75% |
| API Gateway attractor | 4 queries | 0 |
| Billing/idempotency swap | 2 queries | 0 |

### RAGAS Evaluation
```bash
python scripts/run_ragas_eval.py   # run twice; report as range
```

### Manual Latency Benchmark
- Measure `POST /query` end-to-end latency at candidate-pool-size 40 (worst case)
- Compare to Phase 1 baseline (~1.4–2.1s)
- Report honestly in Phase 2 findings doc — do not round up latency to "acceptable"

---

## Decisions Not Made in Phase 2 (Explicitly Deferred)

| Decision | Why Deferred |
|---|---|
| Query rewriting | Phase 1 data shows ranking problem, not recall problem. Re-evaluate after Phase 2 reranker is in. |
| `bge-large` bi-encoder upgrade | Reranker fixes the architectural gap; migration only justified if residual error remains. |
| Postgres FTS (`tsvector`) | Corpus too small (~66 chunks); revisit at ~1,000+ chunks. |
| `ivfflat` ANN index | Same reasoning as Phase 1: exact scan at <1,000 chunks is faster and more accurate. |
| BM25 stemming/lemmatization | Start without it; add only if a specific eval query demonstrably needs it. |
| Chunk-level section-type filtering in retrieval | No eval failure mode this fixes yet. Backlog. |
| Reranker score caching | Demo-scale; not needed. |
