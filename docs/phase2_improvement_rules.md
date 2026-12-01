# Phase 2 — Pre-Registered Retrieval Improvement Rules

> **Purpose:** Pre-registered evaluation criteria, candidate improvement specifications, and strict decision rules for the Phase 2 retrieval improvement cycle prior to running any evaluation or modifying retrieval code.

---

## 1. Background & Retrieval Architecture

The Phase 2 retrieval pipeline combines dense semantic search and sparse lexical search, re-ranked via a cross-encoder model:

```
User Query
    │
    ├── Path A: Vector Search (sentence-transformers/all-MiniLM-L6-v2)
    │     └── Top-20 chunks by cosine similarity (cap=3 per incident)
    │
    ├── Path B: BM25 Lexical Search (rank-bm25 Okapi over chunk text)
    │     └── Top-20 chunks by term frequency (cap=3 per incident)
    │
    ├── Candidate Pool: Union of Path A + Path B (up to 40 unique chunks)
    │
    ├── Cross-Encoder Reranker (cross-encoder/ms-marco-MiniLM-L-6-v2)
    │     └── Re-ranks all candidates by query-chunk joint relevance score
    │
    └── Post-Rerank Diversity Filter
          └── cap=2 per incident applied to top candidates -> Top-5 returned to downstream consumer
```

**Zero LLM API Calls:** All retrieval components (dense embedding, BM25, and cross-encoder reranking) run strictly offline on local compute. No Groq or LLM API calls are expended during retrieval tuning and evaluation.

---

## 2. Pre-Registered Baseline Counts on Existing Evaluation Sets

Under the current production retrieval configuration, baseline performance across existing evaluation sets has been measured as follows:

| Evaluation Set | Scored Items | Top-1 Baseline | Top-5 Baseline | Specific Top-1 Misses |
|---|---|---|---|---|
| `data/eval_set.json` | 30 | **23 / 30** | **27 / 30** | `eval_004` (rank 5), `eval_014` (rank -1), `eval_019` (rank 3), `eval_022` (rank -1), `eval_023` (rank 2), `eval_025` (rank 2), `eval_028` (rank -1) |
| `data/eval_set_fresh_v2.json` | 8 | **5 / 8** | **8 / 8** | `F03` (rank 3), `F06` (rank 2), `F07` (rank 3) |
| `data/eval_set_blind_v3.json` | 5 | **4 / 5** | **5 / 5** | `B01` (rank 3) |

> **Correction Note (2026-11-24):** The initial draft listed `eval_009`, `eval_018`, and `eval_020` as Top-1 misses and `eval_004`, `eval_023`, and `eval_025` as protected hits. Raw baseline execution (`results/phase2_baseline.jsonl`) established that `eval_009`, `eval_018`, and `eval_020` are rank 1 hits (Top-1), while `eval_004` (rank 5), `eval_023` (rank 2), and `eval_025` (rank 2) are Top-1 misses. The miss and hit identities were corrected prior to evaluating any candidate improvement to protect the true 23 baseline hits.

### Specific Passing Baseline Queries to Protect Against Regressions:
- **`data/eval_set.json` (23 Top-1 hits):** `eval_001`, `eval_002`, `eval_003`, `eval_005`, `eval_006`, `eval_007`, `eval_008`, `eval_009`, `eval_010`, `eval_011`, `eval_012`, `eval_013`, `eval_015`, `eval_016`, `eval_017`, `eval_018`, `eval_020`, `eval_021`, `eval_024`, `eval_026`, `eval_027`, `eval_029`, `eval_030`.
- **`data/eval_set_fresh_v2.json` (5 Top-1 hits):** `F01`, `F02`, `F04`, `F05`, `F08`.
- **`data/eval_set_blind_v3.json` (4 Top-1 hits):** `B02`, `B03`, `B04`, `B05`.

---

## 3. The New Evaluation Set (`data/eval_set_blind_v4.json`)

To evaluate retrieval beyond the training/tuning set, `data/eval_set_blind_v4.json` introduces **37 new answerable queries**:
- **Service Coverage:** Covers all 6 services (`auth_service`, `billing_service`, `api_gateway`, `notification_service`, `order_service`, `core_infra`).
- **Postmortem Coverage:** Covers all 22 postmortems in the corpus (1–2 queries per postmortem: 15 postmortems have 2 queries, 7 postmortems have 1 query).
- **Difficulty Tier:** 22 clear queries (1 per postmortem) and 15 paraphrased queries.
- **Verification:** Every entry specifies `"expected_source_doc"` and `"expected_incident_id"`, verified against PostgreSQL.

### Drafting Disclosure & Known Limitations
- **Authorship & Scope:** The `v4` queries were drafted directly by the AI coding assistant, with the full postmortem corpus, prior evaluation results, and known retrieval misses in view (semi-blind: drafted with all 22 postmortems in view).
- **Mechanism Leakage & Observed Baseline:** Rather than being purely behavioral symptom descriptions, some queries contain mechanism terms from the postmortems (e.g. V4-01, 08, 09, 16, 20, 25, 34, 35, 36); not edited after drafting. Because mechanism terms from the postmortems leaked into multiple queries during drafting, expect a high baseline on this set. Results will be reported split by difficulty tier (clear vs. paraphrased). Observed baseline counts from `results/phase2_baseline.jsonl`: Overall Top-1 is 21/37 and Top-5 is 34/37; excluding the four overlapping queries (n=33), Top-1 is 18/33 and Top-5 is 30/33; by tier, clear Top-1 is 13/22 and Top-5 is 20/22, while paraphrased Top-1 is 8/15 and Top-5 is 14/15; per-incident success (all queries hitting) is 10/22 at Top-1 and 19/22 at Top-5.
- **Prior Query Overlaps:** V4-12, V4-23, V4-28, and V4-37 are near-restatements of eval_003, eval_002, B03, and B01 respectively (same incidents, similar wording; B01 is a baseline miss). Consequently, `blind_v4` is not a fully independent holdout. `v4` results will be reported both for all 37 queries and for the 33 queries excluding these four overlapping items.
- **Incident Duplication & Per-Incident Metric:** 15 of the 37 queries are a second phrasing of an already-covered incident; the effective sample size is closer to 22 incidents. Results will be reported per query, per incident, and split by tier. The pre-registered per-incident success definition requires all queries for an incident to hit, and applies to both Top-1 and Top-5.

---

## 4. Frozen Candidate Specification (Candidate A)

### Candidate A: Incident Title on Cross-Encoder Input
- **Specification:** Only in the cross-encoder `rerank` call, each candidate's input text becomes `f"{incident_title}. {chunk_text}"`, with the title fetched from the `incidents` table.
- **Scope & Isolation:** No change to vector search, BM25 indexing/search, pool construction (k=20 from each), diversity cap (cap=2), or final Top-5 truncation. No weights, no synonym map.
- **Hypothesis:** In-pool target chunks rank low (CE rank 7, 10, 3, 15, 2, 2, 18 for the 7 `eval_set.json` misses) partly because chunk text alone lacks incident-level context.
- **Evidence & Selection:** Chosen directly from the tuning-set pool diagnosis, which confirmed that 7 of 7 misses were already present in the union pool (0 pool misses, 7 cross-encoder rerank misses). Candidate 1 (synonym expansion) was not run; its only mechanism—bringing absent chunks into the candidate pool—was not needed for any diagnosed query.

---

## 5. Strict Pre-Registered Decision Rules

A candidate improvement will be accepted and merged into production **if and only if** it satisfies all criteria in a single evaluation pass:

1. **Top-1 Gain on Holdout Set:**
   - On all 37 queries of `blind_v4`:
     $$\text{Top-1}(\text{blind\_v4})_{\text{candidate}} \ge \text{Top-1}(\text{blind\_v4})_{\text{baseline}} + 2 \quad (\ge 23 / 37)$$
   - On the 33 queries of `blind_v4` excluding the four overlapping queries:
     $$\text{Top-1}(\text{blind\_v4}_{\text{no\_overlap}})_{\text{candidate}} \ge \text{Top-1}(\text{blind\_v4}_{\text{no\_overlap}})_{\text{baseline}} + 2 \quad (\ge 20 / 33)$$
   - **Ceiling Rule:** If baseline Top-1 on `blind_v4` were $\ge 34 / 37$, the gain criterion would be classified as "not testable". (Observed baseline is 21/37 and 18/33, so the gain criterion is fully testable).

2. **Holdout Top-5 Non-Regression:**
   $$\text{Top-5}(\text{blind\_v4})_{\text{candidate}} \ge \text{Top-5}(\text{blind\_v4})_{\text{baseline}} \quad (\ge 34 / 37)$$
   Top-5 recall on `data/eval_set_blind_v4.json` must not drop.

3. **Zero Regressions Across All Existing Evaluation Sets:**
   - **`data/eval_set.json`:** Zero regressions among the 23 baseline Top-1 hits (`eval_001`, `eval_002`, `eval_003`, `eval_005`, `eval_006`, `eval_007`, `eval_008`, `eval_009`, `eval_010`, `eval_011`, `eval_012`, `eval_013`, `eval_015`, `eval_016`, `eval_017`, `eval_018`, `eval_020`, `eval_021`, `eval_024`, `eval_026`, `eval_027`, `eval_029`, `eval_030`), maintaining $\ge 23 / 30$ Top-1 and $\ge 27 / 30$ Top-5.
   - **`data/eval_set_fresh_v2.json`:** Zero regressions among the 5 baseline Top-1 hits (`F01`, `F02`, `F04`, `F05`, `F08`), maintaining $\ge 5 / 8$ Top-1 and $\ge 8 / 8$ Top-5.
   - **`data/eval_set_blind_v3.json`:** Zero regressions among the 4 baseline Top-1 hits (`B02`, `B03`, `B04`, `B05`), maintaining $\ge 4 / 5$ Top-1 and $\ge 5 / 5$ Top-5.

### Evaluation Protocol Rules
- **Determinism:** Local hybrid retrieval and cross-encoder ranking produced identical results across four earlier measurement runs. There is zero run-to-run noise.
- **No Iterative Tweaking:** If a candidate fails the decision rule on its first pass, it is considered **FAILED** and immediately reverted. No post-hoc hyperparameter search or selective query modification is permitted.
- **Failure Transparency:** Any rejected candidate, along with its specific regressions and failure modes, must be fully documented in the findings doc.

---

## 6. Methodological Disclosures & Next Steps

1. **Sample Size:** While $n = 37$ queries provides coverage across all 22 postmortems and 6 services, sampling variance across queries remains; run-to-run noise is zero. Strict zero-regression gating on the combined 43 existing scored queries ($30 + 8 + 5 = 43$) protects against regressions.
2. **Exact Count Reporting:** All metrics must be reported as raw fractional counts (e.g., $23 / 30$, $5 / 8$, $4 / 5$, $X / 37$), avoiding misleading percentage comparisons on small subsets.
3. **`eval_001` Diagnostic Plan:** `raw_answer` instrumentation has been committed (SSE endpoint commit, 2026-11-22) and verified. In accordance with the agreed plan, no isolated live API calls are spent on `eval_001`; its diagnosis will be captured automatically during the RAGAS evaluation run where generated answers are produced across the benchmark.
4. **UI Scaffolding Deferred:** Frontend React development remains paused until Phase 2 retrieval tuning and RAGAS evaluations are completed and documented.

---

## 7. Results (Candidate A Accepted)

Candidate A (`ENABLE_CANDIDATE_A=1`) was evaluated in a single deterministic run via `scripts/run_retrieval_eval.py` (`results/phase2_candidate_a.jsonl`) and compared programmatically against `results/phase2_baseline.jsonl` via `scripts/compare_phase2_runs.py`.

### Decision-Rule Evaluation Table

| Pre-Registered Criterion | Baseline / Threshold | Candidate A Result | Outcome |
|---|---|---|---|
| **Holdout Top-1 (all 37)** | Baseline 21/37 ($\ge 23/37$ required) | **26/37** (+5 net gain) | **PASS** |
| **Holdout Top-1 (subset 33 no-overlap)** | Baseline 18/33 ($\ge 20/33$ required) | **23/33** (+5 net gain) | **PASS** |
| **Holdout Top-5 Non-Regression** | Baseline 34/37 ($\ge 34/37$ required) | **34/37** (0 drop) | **PASS** |
| **Holdout Per-Incident (all queries hit)** | Baseline 10/22 Top-1, 19/22 Top-5 | **13/22 Top-1**, **19/22 Top-5** | **PASS** |
| **`eval_set` Zero Regressions (23 hits)** | Baseline 23/30 Top-1, 27/30 Top-5 | **23/30 Top-1** (0 hits lost), **28/30 Top-5** | **PASS** |
| **`fresh_v2` Zero Regressions (5 hits)** | Baseline 5/8 Top-1, 8/8 Top-5 | **5/8 Top-1** (0 hits lost), **8/8 Top-5** | **PASS** |
| **`blind_v3` Zero Regressions (4 hits)** | Baseline 4/5 Top-1, 5/5 Top-5 | **4/5 Top-1** (0 hits lost), **5/5 Top-5** | **PASS** |

**Decision:** All pre-registered criteria passed with zero regressions across all 80 benchmark queries. Candidate A is **ACCEPTED** and enabled by default (`ENABLE_CANDIDATE_A="1"`).

### Specific Query Movements
- **Top-1 Gains (5 queries across 4 distinct incidents on `blind_v4`):**
  - `V4-04` (`Rate limiter auth retry storm 429`): rank 2 $\to$ **1**
  - `V4-14` (`Rolling deploy mixed JWT keys`): rank 2 $\to$ **1**
  - `V4-25` (`Auth billing unexpected dependency`): rank 2 $\to$ **1**
  - `V4-31` (`Postgres pool exhaustion cascading timeout`): rank 2 $\to$ **1**
  - `V4-32` (`Postgres pool exhaustion cascading timeout`): rank 3 $\to$ **1**
- **Top-5 Gain on Tuning Set:**
  - `eval_014` (`Log sink backpressure latency`): rank -1 $\to$ **3** (tuning-set Top-1 remained 23/30; Top-5 increased 27/30 $\to$ 28/30).
- **Other Rank Improvements within Top-5 (3 queries):**
  - `eval_004`: rank 5 $\to$ 4
  - `V4-07`: rank 5 $\to$ 4
  - `V4-30`: rank 5 $\to$ 4
- **Rank Worsenings within Top-5 (2 queries, 0 Top-1 or Top-5 regressions):**
  - `F07` (`fresh_v2`): rank 3 $\to$ 4
  - `V4-11` (`blind_v4`): rank 4 $\to$ 5

### Title-Visible Confound Disclosure
`blind_v4` was drafted with all 22 incident titles visible, and Candidate A prepends the incident title to the cross-encoder input (`f"{incident_title}. {chunk_text}"`). Part of the observed +5 Top-1 gain on `blind_v4` (5 queries across 4 incidents) may reflect queries echoing concepts or wording closer to the incident titles rather than pure generalization, as evidenced by `eval_set` Top-1 remaining unchanged at 23/30. All Phase 3 and Phase 3b results were measured on baseline retrieval prior to Candidate A.
