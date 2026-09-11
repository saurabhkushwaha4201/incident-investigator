# Phase 2 — Complete Reference Document

> This document is the single source of truth for Phase 2. It covers architecture, eval results, diagnosed issues, planned improvements, and the Phase 3 design that addresses what Phase 2 cannot fix.

---

## 0. Phase 2 Architecture

### What Phase 1 Had

Phase 1 was a single-pass pipeline:

```
User Query
    -> Embed query (sentence-transformer)
    -> Cosine similarity against all chunks in DB
    -> Return top-5 chunks by similarity score
    -> LLM generates answer
```

Each postmortem was split at paragraph breaks — roughly 2-4 chunks per document, ~60-120 chunks total in the DB.

### What Phase 2 Added (Three Layers)

```
User Query
    |
[Layer 1] Header-based chunking (at ingestion)
    Split postmortems at ## section headers
    Each chunk = one complete section (Summary, Root Cause, etc.)
    Result: ~9-12 chunks per document, ~360 chunks total
    |
[Layer 2] Hybrid retrieval (at query time)
    Path A: Vector search  -> top-20 chunks by cosine similarity
    Path B: BM25 keyword   -> top-20 chunks by term frequency
    Union both lists (dedup by chunk_id) -> up to 40 candidates
    cap=3 per incident applied upstream to each list
    |
[Layer 3] Cross-encoder reranker
    For each (query, chunk) pair in the 40-candidate pool:
        read both together -> output a relevance score
    Re-rank all 40 by this score
    cap=2 per incident applied to final output
    -> top-5 returned to LLM
    |
LLM generates answer from top-5 chunks
```

### Why Each Layer Was Added

| Layer | Phase 1 problem it addresses |
|---|---|
| Header chunking | Paragraph splits mixed unrelated text into one chunk, weakening vector signal |
| BM25 hybrid | Pure vector search misses exact keyword matches (e.g., specific error codes, service names) |
| Cross-encoder reranker | Bi-encoder similarity conflates semantically similar but factually different incidents (the "API Gateway Attractor" problem) |
| Diversity cap | Without it, one incident dominates all 5 output slots (the eval_004 monopoly) |

### Key Design Decision: All Built Together, Measured In Isolation After

All three components were built in one development cycle, then measured independently using --no-rerank flag (Run B) and baseline comparison (Run A). This sequencing failure — building before measuring — is directly why the chunking regression (Run A: 96-97% -> 86.7%) went undetected until the full measurement pass. The lesson: measure each layer before building the next one.

---

## 1. Eval Results Summary Table

| Stage | Overall Top-5 | Overall Top-1 | Clear Top-5 | Clear Top-1 | Paraphrased Top-5 | Paraphrased Top-1 |
|---|---|---|---|---|---|---|
| Phase 1 baseline | 96-97% (29-30/30) | 60.0% (18/30) | 95.5% (21/22) | 77.3% (17/22) | 100% (8/8) | 12.5% (1/8) |
| Run A: +chunking | 86.7% (26/30) | 63.3% (19/30) | 90.9% (20/22) | 77.3% (17/22) | 75.0% (6/8) | 25.0% (2/8) |
| Run B: +BM25 hybrid (RRF, diagnostic-only) | 80.0% (24/30) | 63.3% (19/30) | 86.4% (19/22) | 72.7% (16/22) | 62.5% (5/8) | 37.5% (3/8) |
| Run C: +reranker (final) | 90.0% (27/30) | 76.7% (23/30) | 90.9% (20/22) | 81.8% (18/22) | 87.5% (7/8) | 62.5% (5/8) |
| Target | 100% | >85% | — | — | — | >75% |

**Stability:** Retrieval accuracy (27/30, 23/30) is identical across 3 independent Run C repeats — no nondeterminism. Latency shows run-to-run variance (~240ms on the mean) and should be treated as a range, not a point value.

**The headline:** Phase 2 traded recall (Top-5: 96-97% -> 90%) for precision (Top-1: 60% -> 76.7%, Paraphrased Top-1: 12.5% -> 62.5%). In a RAG system, rank #1 is what the LLM anchors on — Top-1 matters more than Top-5.

---

## 2. Why Run B (Hybrid) is Worse Than Run A (Vector-Only)

Adding BM25 hybrid retrieval on its own made Top-5 worse (86.7% -> 80.0%), with Top-1 unchanged (63.3%).

A diagnostic with a fully uncapped baseline confirmed two compounding causes:

1. **RRF Dilution (26/30 -> 25/30):** For jargon-heavy technical queries, BM25 keyword ranking is wrong more often than right. Averaging it in via RRF pulls correct-but-not-keyword-matching documents down in rank.
2. **Diversity Cap Exclusion (25/30 -> 24/30):** The cap=3 filter occasionally kicks out a correct chunk that was the 4th or 5th hit from the same incident, whereas uncapped vector search retained it.

**Conclusion:** Hybrid retrieval value is only realized in combination with the reranker (Run C), not standalone. BM25 provides candidate diversity; the reranker provides the ranking signal.

---

## 3. What Still Misses (Run C — 3 queries)

| Eval ID | Tier | Phase 1 status | Phase 2 status | Diagnosis |
|---|---|---|---|---|
| eval_022 | clear | Top-5 miss | Top-5 miss (all runs) | Unchanged — "old account states" vs "read replica lag". Zero vocabulary overlap. Needs query rewriting. |
| eval_014 | clear | Top-5 hit, top-1 wrong | Top-5 miss (all runs) | Regressed — Chunk boundary split symptom text from mechanism text. Correct chunk at rank 6 in raw vector retrieval. |
| eval_028 | paraphrased | Top-5 hit, top-1 wrong | Top-5 miss (all runs) | Regressed — Same mechanism as eval_014. Correct chunk at rank 11 in raw vector retrieval. |

### 3.1. Tracing eval_014 and eval_028

A stage-by-stage tracing script confirmed the failure point:

- Raw vector (k=60, uncapped): Correct chunk at rank 6 (eval_014) and rank 11 (eval_028)
- After cap=3: Still present but pushed down further
- After RRF: Not in top-20
- After reranker: Never seen (not in candidate pool)
- Final output: Miss

The failure happens at stage 1 — raw vector retrieval. Header-based splitting put the query symptom language ("latency spike, no errors") and the document mechanism language ("blocking log writes, thread starvation") into separate chunks with low vector similarity to each other.

*(Note: eval_026 and eval_004, broken in pre-remediation runs, are now fixed by the diversity caps.)*

---

## 4. Targeted Pattern Verification

### The Billing/Idempotency Swap
*Phase 1: Two similar incidents consistently ranked backwards.*

- eval_001: **Top-1 HIT** - Reranker correctly places "Redis fail-open" at rank #1 (score: -0.49 vs -0.84 for idempotency-window). The key: it scores the Summary chunk, not just the Root Cause chunk.
- eval_019: **Top-5 HIT, Top-1 MISS** - Correct doc at rank #3. "Redis fail-open" takes ranks #1 and #2 (cap=2 permits this).

**Verdict:** Partially fixed. eval_001 solved, eval_019 not solved.

### The API Gateway Attractor
*Phase 1: "API Gateway timeout too long" stole rank #1 for four queries.*

- eval_009: **Top-1 HIT** - "DNS TTL stale post deploy" at rank #1
- eval_029: **Top-1 HIT** - "Route regex change 404 storm" at rank #1
- eval_014: **Top-5 MISS** - Chunking regression (see Section 3)
- eval_028: **Top-5 MISS** - Chunking regression (see Section 3)

**Verdict:** Partially fixed. Reranker solved 2/4. The other 2 were victims of chunking, not the attractor.

---

## 5. Diversity Caps — What Worked and What Did Not

cap=2 post-reranker correctly fixed eval_004 (Postgres pool exhaustion monopoly — was filling all 5 slots).

It did not fix eval_019 — cap=2 still permits 2 slots from the same wrong incident ("Redis fail-open" gets ranks #1 and #2), pushing the correct answer to rank #3. The cap prevents complete monopoly but cannot force a better-ranked wrong answer below a worse-ranked correct answer. That requires better ranking signal, not a higher cap.

---

## 6. Latency

| Source | Value |
|---|---|
| benchmark_reranker.py — synthetic 200-char chunks, pool-40, warmed up | ~529ms avg |
| run_eval_phase2.py Run C — real pipeline, excluding LLM | 2126ms mean, 3962ms max |
| Linear scaling prediction: 529ms x (336/200) | ~888ms |
| Unexplained residual | ~1238ms |

Real postmortem chunks average 336 chars (benchmark: 200 chars). Every query with a max chunk >= 600 chars produced >2000ms latency (observed in one instrumented run — not validated across all three Run C repeats given latency variance).

Chunk length explains the gap partially. The ~1238ms residual is likely non-linear cross-encoder scaling (O(n^2) attention) and tokenization overhead. Not profiled further — 2100ms mean is the planning number.

**Phase 3 budget:** treat ~2100ms (excluding LLM) as retrieval cost per turn.

---

## 7. Known Limitations of Phase 2

| # | Limitation | Root Cause | Status |
|---|---|---|---|
| 1 | Top-5 regressed from Phase 1 (96-97% -> 90%) | Header chunking produces more chunks per doc, crowding retrieval slots | Accepted — recall traded for precision |
| 2 | eval_014, eval_028 — permanent Top-5 misses | Chunk boundary split symptom from mechanism text | Open — needs Phase 3 retry or sliding window chunking |
| 3 | eval_022 — vocabulary gap not bridgeable by retrieval | "Old account states" != "read replica lag" in vector space | Open — needs query rewriting (Phase 3) |
| 4 | eval_019 — correct doc at rank 3, not rank 1 | Reranker cannot distinguish two similar billing incidents at Top-1 | Partially mitigated — accepted for Phase 2 |
| 5 | 5 insufficient-evidence queries — always returns an answer | No confidence gate exists in Phase 2 pipeline | Open — system responds confidently on ambiguous queries |
| 6 | Retrieval latency ~2100ms (excl. LLM) | Cross-encoder scales with real chunk length | Partially explained — 1238ms residual unresolved |
| 7 | BM25 hurts recall when used without reranker | RRF dilution on jargon-heavy queries | Documented — design constraint, not a bug |

---

## 8. Known Improvement Candidates (Scoped and Deferred)

### 8.1 Sliding Window Chunking with Overlap

**Targets:** eval_014, eval_028

**What it would do:** Fixed token window (e.g., 300 tokens) slides forward with overlap (e.g., 100 tokens). Symptom text and mechanism text that header chunking split into separate sections would co-exist in an overlap chunk, recovering vector similarity.

**Expected impact:** eval_014 and eval_028 likely return to Top-5. Overall Top-5: 90% -> ~93-95%.

**Scope decision:** **Deferred to after Phase 3 eval (Step 7 in `phase3_plan.md`).** The Phase 3 retry loop targets the same two queries. Building both in the same pass makes recovery unattributable to either fix. Only consider this if eval_014 and eval_028 are still unrecovered after the full Phase 3 eval run.

### 8.2 Summary-First Reranker (Parent-Child Chunking)

**Targets:** Latency (2126ms -> ~700ms estimated)

**What it would do:** At ingestion, store two representations per chunk:
- `chunk_summary` (~100-150 chars): first 1-2 sentences, fed to the reranker
- `chunk_text` (full section): fetched and fed to the LLM after ranking

Cross-encoder cost scales with input length. 150-char summaries vs 336-char mean real chunks -> approximately 2x reranker speedup. Ranking accuracy unchanged.

**Scope decision:** **This is Step 1 and Step 2 of the Phase 3 build order** — it is a prerequisite for the Phase 3 latency budget, not optional. See `phase3_plan.md` Section 3 for sequencing.

---

## 9. Phase 3 Architecture Overview

See [`docs/phase3_plan.md`](phase3_plan.md) for the complete Phase 3 design — build order, component-by-component latency budget, design decision reasoning, risk mitigations, and success criteria.

Brief summary of what Phase 3 must solve and why retrieval cannot:

| Gap | Why retrieval alone cannot fix it |
|---|---|
| eval_022 vocabulary gap | Query and document use disjoint vocabulary — no retrieval tuning bridges a similarity score between texts that don't share words or nearby embedding space |
| eval_014, eval_028 symptom-mechanism gap | Information exists in the index at rank 6-11. A second retrieval attempt with a different query angle can recover it — but only if something decides a second attempt is warranted |
| 5 insufficient-evidence queries | pgvector always returns something. A confident wrong answer is worse than abstaining — but nothing in Phase 1/2 has the concept of refusing |

---

## 10. Net Verdict

Phase 2 achieved its actual, defensible goal: **fixing ranking, not recall.** Top-1 rose 60% -> 76.7%, paraphrased Top-1 rose 12.5% -> 62.5%, both driven specifically by the reranker (Run B alone showed zero Top-1 improvement). This came at a real, accepted cost: Top-5 dropped 96-97% -> 90%, traced to two specific queries (eval_014, eval_028) deferred to Phase 3. Every retrieval-accuracy miss has a confirmed mechanism. Latency's residual gap (~1238ms) does not have a confirmed mechanism and was deliberately left open rather than forced into a false explanation — it is carried forward into Phase 3 as an open constraint (~2100ms/call budget), not a solved problem.

**Do not claim:**
- "No mystery left" or "fully solved" — two queries are deferred, latency residual is unresolved
- "Hybrid retrieval improved things" — it did not, standalone; only in combination with the reranker
- A flat Top-5 point value for Phase 1 instead of a range (96-97%, not 97%)
- Latency stability implied by accuracy stability — accuracy is confirmed stable across 3 runs, latency is not
- The >=600-char latency threshold as "always" or "without exception" — confirmed in one instrumented run only

---

## 11. Interview Summary

*"Phase 2 added three layers to the Phase 1 pipeline: header-based chunking to create semantically coherent chunks, BM25 hybrid retrieval to catch keyword matches that vector search misses, and a cross-encoder reranker that reads each query-chunk pair together to produce a proper relevance ranking. The results: Top-1 accuracy jumped from 60% to 76.7% and Paraphrased Top-1 from 12.5% to 62.5% — the reranker fixed the API Gateway Attractor problem and the billing/idempotency ranking reversal. The cost was a 7-point Top-5 recall drop (96-97% -> 90%), traced to chunking boundary decisions that weakened vector signal for two specific queries. I also found that BM25 alone actively hurts recall — hybrid retrieval value only materialises in combination with the reranker. Three problems remain that retrieval cannot solve: two queries where symptoms and mechanisms use different vocabulary, one query with zero lexical overlap, and five queries where the system should abstain but currently responds confidently with wrong answers. These are Phase 3 targets: query rewriting before retrieval, a confidence gate after retrieval, and an abstain mechanism when evidence is genuinely insufficient."*

