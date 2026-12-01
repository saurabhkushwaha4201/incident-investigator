# Phase 4 — Pre-Registered RAGAS Evaluation Rules

> **Purpose:** Pre-registered evaluation criteria, model specifications, token-budget protocol, and fallback rules for end-to-end RAGAS evaluation on the final pipeline configuration (`Candidate A` enabled, `retries=0`, `temperature=0.0`).

---

## 1. Query Selection & Fixed Ordering

- **Full Evaluation Set:** `eval_001` through `eval_012` from `data/eval_set.json` (12 answerable queries), evaluated in exact sequential order (`eval_001`, `eval_002`, ..., `eval_012`).
- **Pre-Registered Selection:** This contiguous 12-query prefix was locked before observing any RAGAS outputs and includes `eval_001` for diagnostic resolution.
- **Smoke Run Subset:** `eval_001` and `eval_002` (first 2 queries in fixed order).

---

## 2. Pipeline Configuration Under Test

Every query runs through the production LangGraph agent (`services.agent.build_graph()`):
- **Retrieval:** Hybrid Vector (`all-MiniLM-L6-v2`) + BM25 + Cross-Encoder (`ms-marco-MiniLM-L-6-v2`) with **Candidate A enabled** (`ENABLE_CANDIDATE_A="1"`).
- **Retries:** `MAX_RETRIES_OVERRIDE=0` (0 retries).
- **Generation Temperature:** `temperature=0.0` (pinned in `generate_node`).
- **Prompting & Guardrails:** `INVESTIGATOR_SYSTEM_PROMPT` wired in; deterministic citation validation enabled.
- **Caching & Pacing:** `LLM_CACHE_DISABLED=1` and `GROQ_RATE_LIMIT=1`.
- **State Capture:** Save `raw_answer`, final `answer`, `terminal_state` (via `services.ui_state.classify_terminal`), retrieved `contexts`, and per-query token usage for every query.

---

## 3. Ground Truth / Reference Construction

- **Programmatic Extraction:** For each query, the ground-truth `reference` text is extracted programmatically by script from the `## Root Cause` section of the postmortem markdown file (`data/postmortems/*.md`) matching `expected_source_doc`.
- **No Manual Rewriting:** References are never edited or synthesized by hand.

---

## 4. RAGAS Metrics, Judge Model, & Embeddings

- **Framework:** `ragas` Python library.
- **Metrics (4):**
  1. `context_precision`
  2. `context_recall`
  3. `faithfulness`
  4. `answer_relevancy`
- **Judge LLM:** Groq `openai/gpt-oss-20b` (`temperature=0.0`).
  - **Self-Judging Bias Disclosure:** `openai/gpt-oss-20b` is the exact same model used for runtime generation in `generate_node`. Evaluating answers with the same model that generated them can inflate `faithfulness` and `answer_relevancy` scores due to self-preference/distributional bias. Note: `OPENAI_API_KEY` is not configured in `.env`; Groq is the sole configured API provider.
- **Embeddings Model:** Local `sentence-transformers/all-MiniLM-L6-v2` wrapped for RAGAS (`answer_relevancy`), consuming **zero** external API tokens.

---

## 5. Smoke Run & Daily Token Budget Protocol

1. **Smoke Execution:** Install `ragas` and run `scripts/run_ragas.py` on `eval_001` and `eval_002` only, saving raw rows to `results/ragas_smoke.jsonl`.
2. **Token Accounting:** Record total Groq tokens consumed across both agent pipeline execution (precheck/confidence/generate) and RAGAS judge calls.
3. **Extrapolation Rule:** Extrapolate the 2-query token cost to 12 queries. If 12 queries exceed the Groq daily token cap (TPD), split execution across consecutive days strictly following the fixed `eval_001`–`eval_012` order; never drop, reorder, or substitute queries.

---

## 6. `eval_001` Pre-Registered Diagnostic Outcomes

Because `raw_answer` is captured prior to citation validation, `eval_001` (which previously ended in refusal in an earlier smoke stream) will be classified under these pre-registered outcomes if it abstains/refuses:
- **Outcome A:** Validator rejection caused by formatting/syntax error (e.g., missing or malformed `[incident: <id>]` brackets) on content grounded in retrieved incidents.
- **Outcome B:** Validator rejection caused by `raw_answer` citing an incident ID outside the retrieved candidate pool.
- **Outcome C:** Model-level refusal (`raw_answer` itself states insufficient evidence prior to citation validation).

If `eval_001` does not abstain under the final Candidate A + `temperature=0.0` configuration, the exact `raw_answer`, `answer`, and `terminal_state` are reported verbatim.

---

## 7. Install Risk, Custom Judge Policy, & Reporting

- **Python 3.14 Compatibility Risk:** The workspace uses Python 3.14. If `ragas` fails to install or import under Python 3.14, stop immediately and report the exact install/import error.
  - **Environment Note (2026-11-27):** `pip install ragas` failed on Python 3.14 (`scikit-network` lacks a `cp314` Windows wheel and requires Visual C++ Build Tools), so RAGAS runs in a separate Python 3.11 environment (`.venv-ragas`). The scoring protocol is unchanged.
- **No Silent Fallback:** Do not silently replace `ragas` with a custom prompt judge. A lightweight custom judge is only permitted after explicit review, and must be explicitly labeled as a custom judge (not RAGAS).
- **Reporting Protocol:**
  - Report per-query scores for every evaluated item alongside raw sample counts.
  - Do not report percentages on small query counts.
  - Execute once for smoke and once for the full run; never re-run to chase better scores.

---

## 8. Smoke Result and Amendments (2026-11-28)

- **Smoke Run Totals (`results/ragas_smoke.jsonl`):**
  - Pipeline Groq tokens: **5,913** (`eval_001`: 2,954; `eval_002`: 2,959).
  - Judge Groq tokens: **41,631** (`eval_001`: 18,612; `eval_002`: 23,019). Combined total: **47,544**.
  - **Null Metrics (2 of 8):** `eval_001` `context_precision` and `context_recall` both failed with `LLMDidNotFinishException: The LLM generation was not completed. Please increase the max_tokens and try again.`
  - Top-1 retrieval incident IDs for `eval_001` and `eval_002` in `.venv-ragas` (`SQLAlchemy==2.0.58`) matched `results/phase2_candidate_a.jsonl`.
- **`eval_001` Classification:**
  - Classified as `answer_insufficient` (model wrote *"Insufficient evidence..."* and cited two incidents, `ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd` and `f9429508-884d-4337-a87b-ed8b60cc8ada`; `raw_answer` equals `answer`; `abstained` is `False`). None of outcomes A, B, or C applies.
  - *(Note: The earlier Phase 3.5 stream capture (`results/ui_smoke_raw.txt`) on `eval_001` ended in refusal prior to Candidate A and `raw_answer` instrumentation; that trace shows `confidence: MEDIUM`, `abstained: true`, and that `generate` ran, placing the refusal after generation rather than precheck or the confidence gate, though its cause remains unexplained.)*
- **Pre-Registered Full-Run Amendments:**
  - **Judge `max_tokens`:** Set to `4096` once (`ChatGroq(..., max_tokens=4096)`) because of the smoke `LLMDidNotFinishException` failures.
  - **Full Run Scope & Key Split:** All 12 queries (`eval_001`–`eval_012`), all 4 metrics, fixed order, one run (`results/ragas_full.jsonl`). Key A (`GROQ_API_KEY`): `eval_001`–`eval_006`. Key B (`GROQ_API_KEY2`): `eval_007`–`eval_012`. If a key hits its daily token cap, stop and resume the next day from the next query in fixed order.
  - **Scoring & Reporting:** Failed metrics stay `null`, no retries, no averages; report per-query scores and a null count only.
  - **Smoke File Separation:** `results/ragas_smoke.jsonl` remains untouched as a separate record; `eval_001` and `eval_002` are re-run in the full run under the `max_tokens=4096` amendment.

---

## 9. Full Run Results (2026-11-28)

Evaluated in two sequential batches (`eval_001`–`eval_006` via `GROQ_API_KEY`; `eval_007`–`eval_012` via separate account `GROQ_API_KEY2`) into `results/ragas_full.jsonl` and summarized deterministically via `scripts/summarize_ragas.py`.

### Per-Query Scores (12 Queries, Fixed Order, No Averages)

| ID | Terminal State | Conf | Agrees w/ Cand. A Log | Expected Rank | `context_precision` | `context_recall` | `faithfulness` | `answer_relevancy` | Pipeline Tokens | Judge Tokens | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `eval_001` | `answer` | `HIGH` | `match` | 1 | 0.8333 | 1.0000 | 0.4286 | 0.6518 | 2,803 | 26,589 | `raw_answer` contains `"Insufficient evidence"` mid-text; classified `answer`/`HIGH` |
| `eval_002` | `answer` | `MEDIUM` | `match` | 1 | 0.5000 | 0.5000 | 0.7143 | `null (RateLimitError)` | 2,959 | 25,196 | |
| `eval_003` | `answer` | `MEDIUM` | `match` | 1 | 0.7556 | 0.7500 | 0.8000 | 0.7225 | 2,724 | 16,758 | |
| `eval_004` | `answer` | `HIGH` | `match` | 4 | 0.6792 | 1.0000 | 0.8000 | `null (TypeError)` | 2,761 | 15,837 | Retrieved Top-1 `2e79f2ca` (`rank=4` for expected `11869c1e`); cited `11869c1e` (in candidates; correctness not assessed) |
| `eval_005` | `answer` | `MEDIUM` | `match` | 1 | 1.0000 | 0.3333 | 0.8333 | 0.6371 | 2,682 | 19,827 | |
| `eval_006` | `answer` | `HIGH` | `match` | 1 | 1.0000 | 1.0000 | `null (LLMDidNotFinishException)` | `null (RateLimitError)` | 2,937 | 26,389 | |
| `eval_007` | **`low_confidence_list`** | `LOW` | `match` | 1 | 1.0000 | 0.4000 | 0.6667* | 0.1394* | 2,251 | 18,373 | **Flagged: candidate list, not generated answer** |
| `eval_008` | `answer` | `HIGH` | `match` | 1 | 1.0000 | 1.0000 | 0.8000 | 0.3570 | 2,664 | 15,818 | |
| `eval_009` | **`low_confidence_list`** | `LOW` | `match` | 1 | 1.0000 | 1.0000 | 0.5000* | 0.0048* | 2,086 | 18,471 | **Flagged: candidate list, not generated answer** |
| `eval_010` | `answer` | `MEDIUM` | `match` | 1 | 1.0000 | 1.0000 | 0.8889 | `null (TypeError)` | 2,703 | 17,607 | |
| `eval_011` | `answer` | `HIGH` | `match` | 1 | 0.8875 | 1.0000 | 0.8000 | 0.1854 | 2,612 | 22,298 | |
| `eval_012` | `answer` | `HIGH` | `match` | 1 | 1.0000 | 0.8000 | 0.7778 | 0.7038 | 2,728 | 20,795 | |

*\*`eval_007` and `eval_009` ended as `low_confidence_list`; their response-dependent metrics (`faithfulness` and `answer_relevancy`) evaluated a retrieved summary list rather than a generated answer. (`context_precision` and `context_recall` do not use `response`.)*
*Note: `"answer: 10"` (`10 of 12`) is a `terminal_state` count only and must not be read as a success rate (e.g., `eval_001` contains `"Insufficient evidence"` mid-text yet classified `answer`/`HIGH` because `classify_terminal` checks `startswith("insufficient evidence")`).*
*Note: `Agrees w/ Cand. A Log` (`top1_match`) reflects agreement with `candidate_a_top1_incident_id` in `results/phase2_candidate_a.jsonl`, not expected-incident correctness; `Expected Rank` shows the expected incident's rank from `results/phase2_candidate_a.jsonl` (`1` on `11 of 12` rows, `4` on `eval_004`).*

### Counts, Tokens, and Null Breakdown
- **Candidate A log agreement & expected rank:** `top1_match = match` (agrees with `results/phase2_candidate_a.jsonl` Top-1, not expected-incident correctness) on `12 of 12` rows. In `results/phase2_candidate_a.jsonl`, the expected incident ranked `1` on `11 of 12` rows (including `eval_007` and `eval_009`) and `4` on `eval_004`.
- **Post-hoc descriptive citation check (not in resume claims):** Comparing 8-character incident ID prefixes against `expected_incident_id` in `results/phase2_candidate_a.jsonl`, `10 of 10` `answer` rows cited their expected incident ID (`eval_001` also cited a second retrieved incident, `f9429508`); the `2` `low_confidence_list` rows (`eval_007`, `eval_009`) cited none.
- **Terminal states (`12` queries):** `answer`: `10`, `low_confidence_list`: `2` (`eval_007`, `eval_009`).
- **Token totals:**
  - Key A (`eval_001`–`eval_006`): pipeline `16,866`, judge `130,596`, combined `147,462`.
  - Key B (`eval_007`–`eval_012`): pipeline `15,044`, judge `113,362`, combined `128,406`.
  - Total (`12` queries): pipeline `31,910`, judge `243,958`, combined `275,868`.
- **Null counts by cause (`5 / 48` total nulls):**
  - `context_precision`: `0 / 12` null (`rate_limit=0`, `other=0`).
  - `context_recall`: `0 / 12` null (`rate_limit=0`, `other=0`).
  - `faithfulness`: `1 / 12` null (`rate_limit=0`, `other=1` non-rate-limit error: `eval_006` `LLMDidNotFinishException`).
  - `answer_relevancy`: `4 / 12` null (`rate_limit=2`: `eval_002`, `eval_006` `RateLimitError`; `other=2` non-rate-limit errors: `eval_004`, `eval_010` `TypeError`).

### Required Caveats & Findings
- **Flagged `low_confidence_list` Rows (`eval_007`, `eval_009`):** The confidence gate rated `LOW` even though the expected incident ranked `1` in `results/phase2_candidate_a.jsonl`; cause not investigated. Because both ended as `low_confidence_list`, their `faithfulness` and `answer_relevancy` scores evaluate a retrieved candidate list rather than a generated answer and are excluded from any generation-quality statement.
- **Same-Model Judge Caveat:** The judge LLM (`openai/gpt-oss-20b`) is the exact same model used for runtime answer generation, which can inflate scores due to self-judging bias.
- **`answer_relevancy` Caveat:** `answer_relevancy` is not usable here as an answer-quality metric: it scored `low_confidence_list` candidate lists (`0.1394` on `eval_007`, `0.0048` on `eval_009`), scored low on grounded, cited `answer` rows (`0.3570` on `eval_008`, `0.1854` on `eval_011`), scored higher on `eval_001` (`0.6518`) despite its `"Insufficient evidence"` text than on `eval_008` or `eval_011`, and failed on `4 / 12` queries. It does not track answer quality in this run.
- **`eval_004` Expected vs. Top-1 Retrieval (`11869c1e` vs. `2e79f2ca`):** For `eval_004`, Candidate A retrieved `2e79f2ca-6d2d-48b6-b394-72ae179c8507` at Top-1 (`top1_match=match` reflects consistency with `results/phase2_candidate_a.jsonl`, not expected-doc Top-1), while the expected incident `11869c1e-ae0e-4a06-a6fa-0bf73ab3e822` (*Idempotent upsert race billing undercount*) ranked `4` in `results/phase2_candidate_a.jsonl`. The generated answer cited only `11869c1e-ae0e-4a06-a6fa-0bf73ab3e822` (present in the retrieved candidates and matching the expected ID); answer correctness was not assessed.
- **`eval_001` Outcome Under Amended Rules:** Under `max_tokens=4096` and `temperature=0.0`, `eval_001` produced `terminal_state: answer` (`confidence: HIGH`, `abstained: False`, `raw_answer == answer`), citing both `ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd` and `f9429508-884d-4337-a87b-ed8b60cc8ada` before stating `"Insufficient evidence to determine which of these (or another issue) caused the current double-charge reports"` mid-text and listing log checks. All 4 RAGAS metrics succeeded (`0.8333`, `1.0000`, `0.4286`, `0.6518`). Because the query did not abstain (`abstained=False`), **none of pre-registered outcomes A, B, or C applies** (per Section 6). Across the three recorded `eval_001` runs — earlier SSE `refusal`, RAGAS smoke `answer_insufficient`, and RAGAS full `answer` — `eval_001` produced **three different outcomes across three runs under non-identical configs**.
