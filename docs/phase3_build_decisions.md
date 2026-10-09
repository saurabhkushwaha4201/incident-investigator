# Phase 3 — Pre-Build Decisions Log

> This document captures every design decision made before coding starts.
> It is the authoritative reference for Phase 3. Update it if a decision changes mid-build; do not leave stale choices here.

---

## Decision 0 — Orchestration: LangGraph StateGraph (NOT a plain Python loop)

**Decision: Use LangGraph.** The plain-loop code snippets in Decisions 6 and 7 were
placeholders — they do not reflect the actual implementation approach.

**Why this is forced, not optional:**

1. **PRD is explicit.** The tech stack table names LangGraph as the agent framework.
   Phase 3.5's streaming UI depends on `LangGraph.astream_events()` — a plain `while`
   loop does not emit node-transition events; building that streaming layer from scratch
   would cost more time than using LangGraph correctly.

2. **LangGraph 1.2.11 is already installed** (confirmed: `pip show langgraph`). No new
   dependency, no version negotiation needed.

3. **The control flow maps cleanly to a graph.** The Phase 3 pipeline has one cycle
   (confidence LOW → retry → back to retrieval), one terminal branch (abstain), and
   two linear paths (HIGH/MEDIUM → generate; retries exhausted → abstain gate).
   That is exactly what a `StateGraph` with conditional edges was designed for.

**What this means concretely for the implementation:**

```
StateGraph nodes:
  rewrite_query_node     → runs make_rewrite_query() LLM call
  retrieve_node          → calls retrieve_hybrid() + rerank_by_summary()
  confidence_check_node  → calls generate_structured() for confidence JSON (with temperature=0.0)
  generate_node          → calls build_query_prompt() + generate()
  precheck_node          → calls generate_structured() to flag vague queries (with temperature=0.0)
  abstain_node           → returns structured "insufficient evidence" response

Conditional edges from confidence_check_node:
  if confidence HIGH or MEDIUM  → generate_node
  if confidence LOW and retry_count < MAX_RETRIES  → rewrite_query_node
  if confidence LOW and retry_count >= MAX_RETRIES → abstain_node
```

**AgentState must be a Pydantic `BaseModel`, not a `@dataclass` or `TypedDict`:**

LangGraph 1.x state must be a `TypedDict` or Pydantic `BaseModel` to round-trip
correctly through `.invoke()`. A plain `@dataclass` does not. Use:

```python
from pydantic import BaseModel
from typing import Optional, List, Dict, Any

class AgentState(BaseModel):
    query: str
    rewritten_query: str = ""
    candidates: List[Dict[str, Any]] = []
    confidence: str = ""          # HIGH | MEDIUM | LOW
    retry_count: int = 0
    abstained: bool = False
    answer: Optional[str] = None
```

**State bloat control (PRD Section 3, Phase 3 bullet) vs Real Data:**
LangGraph accumulates all tool outputs into shared state by default. Initially, we decided the state reducer must keep only `candidates` from the current retrieval attempt by overwriting `candidates` (the default LangGraph reducer for non-list fields). 
*Decision updated*: Real data showed a 100% harm rate on false-positive retries because new chunks overwrote perfectly good baseline chunks. We now manually Union and deduplicate candidates within `retrieve_node` before slicing to top-5, preventing retry degeneration.

**Impact on Decision 6/7 code snippets:**
- Decision 6's `break` → becomes a conditional edge: `retry_count >= MAX_RETRIES`
  routes to `abstain_node` instead of looping back.
- Decision 7's `AgentState` → change to `BaseModel` (above).
- `run_eval_phase3.py` reads `state.abstained` — field name unchanged, type is still `bool`.

**What to confirm before wiring the graph (before Step 3):**
Run a minimal `StateGraph` smoke test with a dummy two-node graph passing an
`AgentState` through `.invoke()`. Confirm the Pydantic model round-trips without
field-coercion errors. This is the LangGraph gotcha flagged in the PRD review — catch
it on a toy graph, not mid-build.

---

## Decision 1 — DB Migration Strategy for `chunk_summary`

**Decision: Option A — raw `ALTER TABLE` + one-shot backfill script.**

```sql
ALTER TABLE chunks ADD COLUMN chunk_summary TEXT;
```

Followed by `scripts/backfill_chunk_summaries.py` that reads all existing Chunk rows,
calls `make_chunk_summary_cheap(c.section_type, c.chunk_text)` per row, and bulk-updates.

**Why not re-seed:** `chunk_summary` is independent of the embedding column. Re-seeding
would regenerate ~360 embeddings at zero accuracy benefit — wasted compute.
Only reach for a re-seed if the ingestion pipeline itself needs re-validation for
a separate reason.

**Files touched:**
- `models/db_models.py` — add `chunk_summary = Column(Text, nullable=True)` to `Chunk`
- `scripts/backfill_chunk_summaries.py` — new one-shot migration script
- `services/ingestion.py` — `_ingest_postmortem_chunks()` populates `chunk_summary` at ingest time for new incidents going forward

---

## Decision 2 — `make_chunk_summary_cheap()` Implementation

**Agreed implementation (strip header first, handle short sections, prefix with section label):**

```python
import re

def make_chunk_summary_cheap(section_type: str, chunk_text: str) -> str:
    # Strip leading "## Header" line (handles ## and ###, optional trailing whitespace)
    body = re.sub(r"^#+\s*.+?\n", "", chunk_text.strip(), count=1).strip()
    body = " ".join(body.split())  # collapse whitespace/newlines

    sentences = body.split(". ")
    if not sentences or not sentences[0]:
        # Degenerate: section shorter than one real sentence
        first_sentence = body[:150] or "No content."
    else:
        first_sentence = sentences[0]
    if not first_sentence.endswith("."):
        first_sentence += "."

    label = section_type.replace("_", " ").title() if section_type else "Section"
    return f"{label}: {first_sentence}"
```

**Lives in:** `services/embedder.py` (alongside `chunk_text_by_headers()`).

**Mandatory pre-Step-2 gate:** Run this against all ~360 real corpus chunks before
measuring `rerank_by_summary()` latency. A summary that is the raw `## Header` line
is noise, not signal — it would corrupt the reranker's input for exactly the sections
that matter most. Verify output looks like:
```
Root Cause: All services forward logs to a local logging agent (DaemonSet).
Timeline: At 14:03 UTC the on-call engineer was paged for elevated p99 latency.
```
not:
```
## Root Cause\nAll services forward logs...
```

---

## Decision 3 — `rerank_by_summary()` Placement

**Decision: Add to existing `services/reranker.py` alongside `rerank()`.**

Shared singleton `_reranker = CrossEncoder(...)` — one model load, not two.
`rerank()` (existing, Phase 1/2 baseline) stays untouched.
`rerank_by_summary()` is a new exported function that expects `chunk_summary` key
in each candidate dict.

```python
def rerank_by_summary(query: str, candidates: list[dict], top_k: int = 5) -> list[dict]:
    """
    Same cross-encoder, but scores (query, chunk_summary) instead of (query, chunk_text).
    Candidates must have a 'chunk_summary' key populated (Step 1 prerequisite).
    Returns same dicts as input with 'reranker_score' added, sorted descending, sliced to top_k.
    """
    if not candidates:
        return []
    pairs = [(query, c["chunk_summary"]) for c in candidates]
    scores = _reranker.predict(pairs)
    ranked = sorted(zip(candidates, scores), key=lambda x: -x[1])
    return [{**c, "reranker_score": float(score)} for c, score in ranked[:top_k]]
```

---

## Decision 4 — Structured Output: Split by Field Count

**Two tiers, not a uniform solution:**

### Tier 1: Query Rewrite (single string field)
- Tight prompt + `.strip()`. No JSON schema enforcement.
- Prompt must ask for "the rewritten query only, one line, no explanation."
- Implemented as `rewrite_query(query: str, previous_rewrite: str | None) -> str` in
  `services/llm.py` (or `services/agent.py` — see Decision 3 note).

### Tier 2: Confidence Check + Abstain Decision (multiple fields)
- Use Groq's `response_format: {"type": "json_object"}` mode.
- Add a shared helper to `services/llm.py`:

```python
def generate_structured(prompt: str, role: Role = Role.RUNTIME, system: str | None = None) -> dict:
    """
    Like generate(), but requests JSON output and parses the response.
    Retries once if the first response is not valid JSON.
    Raises ValueError if two consecutive attempts both fail to parse.
    """
```

- **Confidence check schema:**
  ```json
  {"confidence": "HIGH|MEDIUM|LOW", "reasoning": "...", "should_retry": true|false}
  ```
- **Abstain decision schema:**
  ```json
  {"abstain": true|false, "reasoning": "..."}
  ```

Both Step 4 (confidence check node) and Step 5 (abstain gate) call `generate_structured()`. Note that temperature is pinned to 0.0 for deterministic outputs.

---

## Decision 5 — Confidence Check LOW Semantics

**Downgraded from "must fix" to "30-second prompt review."**

The architecture already prevents the conflation risk: `abstain_check_node` is a
separate LLM call that never receives `confidence_check`'s raw reasoning. The abstain
decision structurally cannot be made from inside the confidence check step.

**Single action item:** Review the confidence-check prompt before wiring Step 4. Ensure it:
- Returns the structured JSON above (confidence + reasoning + should_retry)
- Is NOT phrased to invite a user-facing "I don't know" response
- Anchors `should_retry: false` when confidence is HIGH or MEDIUM
- Uses paired HIGH and LOW exemplars that explicitly demonstrate the boundaries using scenarios separate from the eval dataset.

No redesign needed.

---

## Decision 6 — Retry Degeneration Guard (Elevated)

**Decision: Build it now, not later.**

Rationale: `embed_texts()` is already in the pipeline. One cosine check between
`original_rewrite` and `retry_rewrite` is ~10ms and zero new infrastructure.
"Log and manually spot-check" only catches degeneration during the session you're
watching — a future prompt tweak that regresses retry diversity would not be caught.

**Implementation — in the `rewrite_query_node`, before accepting the retry rewrite:**

```python
from numpy import dot
from numpy.linalg import norm

def _cosine_similarity(a: list[float], b: list[float]) -> float:
    return dot(a, b) / (norm(a) * norm(b))

# In rewrite_query_node, after generating retry_rewrite:
orig_vec = embed_texts([state.rewritten_query])[0]
retry_vec = embed_texts([retry_rewrite])[0]
sim = _cosine_similarity(orig_vec, retry_vec)   # ← sim assigned BEFORE use
if sim > 0.95:
    logger.warning(
        "Retry rewrite too similar to original (sim=%.3f) — treating as budget exhausted",
        sim,
    )
    # In LangGraph: route to abstain_node instead of back to retrieve_node
    return {"retry_count": MAX_RETRIES}  # forces MAX_RETRIES branch on next edge eval
```

> **Bug fixed:** original snippet referenced `sim` in the `logger.warning` call before
> assigning it — a `NameError` on the first real degeneration hit. `sim = ...` now
> precedes the `if` check.

Threshold of 0.95 is a starting point — log the similarity values on the eval set
to validate it doesn't fire on genuinely diverse rewrites.

---

## Decision 7 — `run_eval_phase3.py` Output Contract

**Decision: Use `AgentState.abstained: bool` directly — no string-matching.**

String-matching "Insufficient" on the response text breaks the moment the abstain
message is reworded. A structured field doesn't.

**`AgentState` (defined in `services/agent.py`) must include:**
```python
from pydantic import BaseModel
from typing import Optional, List, Dict, Any

class AgentState(BaseModel):
    query: str
    rewritten_query: str = ""
    candidates: List[Dict[str, Any]] = []
    confidence: str = ""
    retry_count: int = 0
    abstained: bool = False
    answer: Optional[str] = None
```

**`run_eval_phase3.py` output contract (4 metrics):**

| Metric | How measured |
|---|---|
| `recovery_count` | eval_014, eval_022, eval_028: count where correct doc is in top-5 |
| `abstain_accuracy` | 5 insufficient-evidence queries: count where `state.abstained == True` |
| `regression_count` | 27 Phase-2-correct queries: count where correct doc is no longer in top-5 |
| `retry_rate` | all 35 queries: `state.retry_count > 0` / 35 — measured, not targeted |

---

## Summary: What Gets Built (Net New Files)

| File | Type | Purpose |
|---|---|---|
| `services/agent.py` | **New** | Agentic loop: rewrite → retrieve → confidence → retry → generate → abstain |
| `scripts/backfill_chunk_summaries.py` | **New** | One-shot migration to populate `chunk_summary` for existing ~360 chunks |
| `scripts/run_eval_phase3.py` | **New** | Phase 3 eval: recovery, abstain, regressions, retry rate |

## What Gets Extended (No Removals)

| File | Change |
|---|---|
| `models/db_models.py` | Add `chunk_summary` column to `Chunk` |
| `services/embedder.py` | Add `make_chunk_summary_cheap()` |
| `services/reranker.py` | Add `rerank_by_summary()` alongside existing `rerank()` |
| `services/llm.py` | Add `generate_structured()`, `rewrite_query()`, confidence/abstain helpers |
| `services/ingestion.py` | `_ingest_postmortem_chunks()` populates `chunk_summary` on new incidents |

## What Is Untouched (Phase 1/2 Baseline — Never Modify)

- `services/retrieval.py` → `retrieve_top_k()` (Phase 1 baseline, do not touch)
- `services/retrieval.py` → `retrieve_hybrid()` (called by agent loop, not replaced)
- `services/reranker.py` → `rerank()` (existing function, baseline comparison)
- `scripts/run_eval.py` (Phase 1 eval — regression baseline)
- `scripts/run_eval_phase2.py` (Phase 2 eval — 0-regression success criterion)

---

## Build Order (from `phase3_plan.md` Section 3)

```
Step 1  ALTER TABLE + make_chunk_summary_cheap() + backfill + ingestion update
Step 2  rerank_by_summary() — measure real latency, confirm ~600-900ms projection
Step 3  rewrite_query() node — standalone test on eval_022 + 22 clear queries
Step 4  confidence_check node — standalone test on 27 known-correct queries
Step 5  Full retry loop (Steps 3+4 wired) — test on eval_014 + eval_028
Step 6  Abstain gate — test on 5 insufficient-evidence queries
Step 7  run_eval_phase3.py — full run, all 4 metrics
```

**Do not wire the next step until the current one passes its standalone test.**
This is the exact lesson from Phase 2's build-together-measure-after mistake.
