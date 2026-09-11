# Phase 3 — Agentic RAG: Detailed Plan

> **Scope:** This document covers the design, build order, latency budget, risks, and
> success criteria for Phase 3. Read `phase2_eval_findings.md` first — specifically
> Section 7 (Known Limitations) — for the confirmed Phase 2 gaps that define Phase 3''s scope.

---

## 1. Why Phase 3 Exists (The Structural Argument)

Phase 1 and Phase 2 are both single-pass: query in, 5 chunks out, answer generated,
done. No step in that pipeline can look at its own output and decide it is wrong.
That single fact is the root cause of all three remaining Phase 2 gaps:

| Gap | Why it is structurally unfixable by more retrieval tuning |
|---|---|
| eval_022 — "old account states" vs "read replica lag" | Query and document use genuinely disjoint vocabulary. No amount of reranking or chunking fixes a similarity score between two texts that do not share words or nearby embedding space. Something has to translate one vocabulary into the other before retrieval runs. |
| eval_014, eval_028 — correct doc at rank 6-11 | The information exists in the index. The failure is "didn't look in the right place the first time" — which is exactly what a second attempt with a different query angle can fix, but only if something decides a second attempt is warranted. |
| 5 insufficient-evidence queries | Cosine similarity always returns something. pgvector does not have a "no good match" output. Confidently returning 5 irrelevant results is worse than saying "I don't know," but nothing in Phase 1/2 has the concept of refusing. |

Phase 3 is not "add more AI for its own sake." It specifically closes gaps that have a
named, confirmed mechanism and no retrieval-side fix. Anything in Phase 3 not in
service of these three gaps is scope creep and should be treated with the same
scepticism applied to Phase 2 components.

---

## 2. Design Decisions and the Reasoning Behind Each

### 2.1 Query Rewriting Runs Before Retrieval, Not Only on Retry

**Decision:** Step 1 rewrites the query into SRE/technical vocabulary before the
first retrieval attempt.

**Reasoning:** You could argue for only rewriting on retry, saving an LLM call on the
~85% of queries that do not need it. But eval_022''s failure mode — vocabulary gap,
not ranking gap — means the first retrieval attempt is already doomed if the raw user
query is used verbatim. Rewriting only after a failed attempt still burns a full
retrieval cycle (~2100ms) on a query you already have reason to expect will miss.
Rewriting upfront costs one LLM call (~300-500ms) on every query but avoids paying
for a retrieval cycle you do not need. Front-load the cheap step to avoid the
expensive one when possible.

**Counter-consideration to test, not assume:** For the ~77% of clear-tier queries
that already work at Top-1 without rewriting, does the rewrite step ever hurt them —
e.g., over-technicalising a query that was already fine? Run the 22 clear queries
through Step 1 and diff the rewritten vs. original query retrieval result. If rewriting
regresses any of the 17 that currently hit Top-1, that is a real cost to weigh against
the eval_022 fix, not a hypothetical.

---

### 2.2 Confidence Check Reads Summaries, Not Full Chunk Text

**Decision:** Step 3 shows the LLM chunk_summary for the top-3, not chunk_text.

**Reasoning:** The confidence check does not need the full 800-1000 char Root Cause
section to judge "does this look like it is about the same symptoms." It needs enough
to judge topical relevance, which the summary carries by design. Feeding full text
costs LLM tokens and latency for no accuracy benefit, since the confidence check job
ends the moment it decides retry-vs-generate. This follows the same logic that
motivates rerank_by_summary().

---

### 2.3 Retry Cap is 2 — An Explicit Constant, Not a Magic Number

**Reasoning:** Set by latency arithmetic. One retry already pushes total latency to
~5500ms with raw-chunk reranking (too slow for a live demo) or ~1400ms retrieval with
rerank_by_summary() applied. Two retries doubles the retrieval-side cost again. If
rerank_by_summary() does not land near the projected ~600-900ms — which is a
projection, not yet a measurement — the retry cap of 2 may need to drop to 1 to stay
under a usable demo latency.

This constant should be revisited after the first real latency measurement, not left
as a static assumption.

---

### 2.4 Abstain Gate is a Separate Node from Confidence Check

**Reasoning:** You could combine "is confidence low" and "should we abstain" into one
LLM call. Keeping them separate is deliberate:
- Confidence check job: "retry or don't", evaluated against the current retrieval attempt.
- Abstain job: "given retries are exhausted, is anything in the index a real match" — a different question, asked once, after all retry budget is spent.

Conflating them risks a model that decides to abstain on attempt 1 before a second
query angle was tried, which would make the 5 insufficient-evidence queries pass for
the wrong reason and silently undercount how often retry is actually earning its
latency cost.

---

### 2.5 State Keeps Only the Latest Retrieval, Not Full Retry History

**Reasoning:** Accumulating every retry raw candidates would let a rejected
first-attempt chunks leak into the final answer evidence, or dilute the confidence
check on attempt 2 with stale candidates from a query angle already decided to not
work. Only the current best attempt should be live.

---

## 3. Build Order — and Why This Order Specifically

```
Step 1  chunk_summary column migration + backfill
Step 2  rerank_by_summary() — standalone, measured against real corpus
Step 3  Query rewriting node — standalone, tested on eval_022 + 22 clear queries
Step 4  Confidence check node — stress-tested against 27 known-correct queries
Step 5  Full retry loop — tested against eval_014 and eval_028
Step 6  Abstain gate — tested against 5 insufficient-evidence queries
Step 7  Full run_eval_phase3.py — recovery, abstain accuracy, regression check
```

**Step 1 first:** Prerequisite for rerank_by_summary(), which is itself a prerequisite
for the latency budget the retry loop depends on. Building the agent loop before this
exists means testing it against a ~5500ms-per-retry baseline already known to be too
slow — debugging agent logic and latency at the same time is harder than separately.

**Step 2 before anything agentic:** Confirm the ~600-900ms projection before building
anything on top of it. If it does not land near that number, the retry cap (2.3) and
the retry-viability argument (2.1) both need to be revisited before the agent loop is
built around a false latency assumption.

**Step 3 standalone before the loop:** Isolates the rewrite step effect from the retry
loop effect. If eval_022 gets fixed by rewriting alone, that is attributable to Step 1
of the pipeline, not to the agentic loop as a whole.

**Step 4 before wiring the retry branch:** A confidence check that flags known-good
retrievals as LOW is a model-choice problem, not an architecture problem. Catching it
before it causes regressions in the final eval is cheaper than debugging it after.

**Step 6 last:** Abstain depends on the retry loop being in place — abstain only fires
after retries are exhausted. Cannot be tested meaningfully before Step 5.

**Step 7 only after all five pieces are individually validated:** If the final number
disappoints, you already know which individual piece to suspect — instead of debugging
a five-component system at once, which is the exact failure mode Phase 2 built-together
mistake caused, and the reason that mistake is worth avoiding again.

**Explicitly held back:** Sliding-window chunking targets the same two failures
(eval_014, eval_028) that the retry loop targets. Running both in the same pass makes
any recovery unattributable. Consider it only after Step 7, and only if eval_014 and
eval_028 are still unrecovered.

---

## 4. Full Pipeline

```
User Query
    |
Step 1: Query Rewriting                         [NEW]
    LLM rewrites user natural language into
    SRE/technical vocabulary before retrieval
    |
Step 2: Retrieval                               [Phase 2 pipeline]
    Hybrid BM25 + Vector retrieval              with chunk_summary backfill
    Cross-encoder reranker (on summaries)       and rerank_by_summary()
    Diversity cap (cap=2 post-rerank)
    |
Step 3: Confidence Assessment                   [NEW]
    LLM reads top-3 chunk_summaries
    Output: HIGH / MEDIUM / LOW
    |
   HIGH / MEDIUM           LOW  (retry budget: MAX_RETRIES=2)
    |                       |
    |               Rewrite query from different angle
    |               -> back to Step 2
    |               (state = latest retrieval only)
    |
Step 4: Answer Generation                       [same as Phase 1/2]
    LLM reads full chunk_text of top-5 results
    Generates answer with incident citation
    |
Step 5: Abstain Gate                            [NEW]
    After retry budget exhausted, still LOW:
    Return "Insufficient information" response
```

---

## 5. Latency Budget

*All retrieval figures assume rerank_by_summary() is in place. Confirm Step 2
measurement before treating these as reliable.*

| Component | Cost | Basis |
|---|---|---|
| Query rewrite (Step 1) | ~300-500ms | Single structured-output LLM call, short I/O |
| Retrieval + summary reranking (Step 2) | ~600-900ms (projected — confirm first) | Summaries ~120 chars vs ~800-1000 chars raw; cross-encoder scales with input length |
| Confidence check (Step 3) | ~300-500ms | Reads 3 short summaries, small output schema |
| Generation (Step 4) | ~800ms | Unchanged — LLM still reads full chunk_text |
| No-retry total | ~2000-2700ms | Acceptable for live demo |
| One-retry total | ~2900-3700ms | Plausible if retries are the minority case |
| Two-retry total | ~3800-4700ms | Practical ceiling — argument for MAX_RETRIES=2 not higher |

The core mitigating design choice is conditional retry. Most queries — the ~77% of
clear queries already at Top-1, plus ~90%+ at Top-5 — should hit HIGH/MEDIUM
confidence on the first pass and never enter the retry branch. Average latency across
the eval set should stay much closer to the no-retry row than the two-retry row.

Track retry rate across the 35-query eval set as its own metric, not just the accuracy
outcomes.

---

## 6. Risks and How to Catch Them Early

### Risk 1 — Confidence Check Reliability

If the LLM is overconfident (rarely retries when it should), eval_014/eval_028 stay
unrecovered. If it is underconfident (retries when top-3 was fine), latency cost is
paid for nothing and correct queries may regress.

**Mitigation (Step 4):** Run the confidence check node alone against the 27
currently-correct queries before wiring the retry branch. Verify HIGH or MEDIUM on all
of them. A confidence check that flags known-good retrievals as LOW is a model-choice
problem — catch it before it costs a regression.

---

### Risk 2 — Retry Query Degeneration

Nothing prevents the retry rewrite from producing a query very similar to the first
rewrite. The prompt asks for "a different angle" but does not verify it.

**Mitigation:** Log both rewrites during testing and manually spot-check for actual
angle diversity before trusting the retry mechanism on the full eval set.

---

### Risk 3 — Abstain Over-Triggering

An overly conservative abstain prompt could fire on genuinely-answerable queries that
just took 2 retries, turning a recoverable query into a false "I don''t know."

**Mitigation:** The regression check (target: 0 regressions on 27 known-correct
queries) catches this directly. Do not skip it as "obviously fine" once the other two
targets pass.

---

### Risk 4 — Latency Projection Does Not Hold

rerank_by_summary() at ~600-900ms is a projection, not a measurement. If it lands
closer to 2100ms in practice, the latency budget in Section 5 needs to be redone
before committing to MAX_RETRIES=2.

**Mitigation:** Step 2 in the build order is a standalone measurement deliberately
placed before anything else depends on the projection.

---

## 7. Success Criteria

| Criterion | Target | Why This Threshold |
|---|---|---|
| Recovery on eval_014, eval_028, eval_022 | >= 2 of 3 | Direct test of whether the agentic layer earns its complexity and latency cost. Fewer than 2 recovered means the architecture is not delivering on its stated purpose. |
| Abstain accuracy on 5 insufficient-evidence queries | >= 4 of 5 | Tests whether the system knows what it does not know — previously impossible by construction. |
| Regressions on 27 previously-correct queries | 0 | Guardrail against retry/abstain machinery doing net harm. Fixing 2 hard queries by breaking 3 easy ones is a worse system. |

---

## 8. Phase 3 Eval Targets (Numeric)

| Metric | Phase 2 baseline | Phase 3 Target |
|---|---|---|
| Top-5 accuracy | 90.0% (27/30) | >93% |
| Top-1 accuracy | 76.7% (23/30) | >82% |
| Paraphrased Top-1 | 62.5% (5/8) | >75% |
| Abstain rate on insufficient-evidence queries | 0% (0/5) | >80% (4/5) |
| Retry rate (% of queries that use retry branch) | — | Measured, not targeted |
| Regressions on Phase 2 correct queries | — | 0 |

---

## 9. Concrete Next Steps

1. Add chunk_summary column to the chunks table. Write make_chunk_summary_cheap()
   using the first 2 sentences of chunk_text. Backfill all existing chunks.

2. Implement rerank_by_summary() — same cross-encoder, input changes from chunk_text
   to chunk_summary. Measure real-world latency against the full eval set before
   proceeding. Confirm or correct the ~600-900ms projection.

3. Wire and standalone-test the query rewrite node against eval_022 and the 22 clear
   queries. Check for the regression risk described in Section 2.1 before connecting
   the retry branch.

4. Wire the confidence check node. Run it against the 27 known-correct queries and
   verify HIGH/MEDIUM on all before connecting the retry branch.

5. Connect the full retry loop. Test specifically against eval_014 and eval_028.

6. Add the abstain gate. Test against the 5 insufficient-evidence queries.

7. Run scripts/run_eval_phase3.py — recovery, abstain accuracy, retry rate, and
   regression. Only after this run decide whether sliding-window chunking is needed.
