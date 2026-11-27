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
- **No Silent Fallback:** Do not silently replace `ragas` with a custom prompt judge. A lightweight custom judge is only permitted after explicit review, and must be explicitly labeled as a custom judge (not RAGAS).
- **Reporting Protocol:**
  - Report per-query scores for every evaluated item alongside raw sample counts.
  - Do not report percentages on small query counts.
  - Execute once for smoke and once for the full run; never re-run to chase better scores.
