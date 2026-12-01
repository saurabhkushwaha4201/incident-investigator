# Phase 3b — Pre-Registered Generation & Citation Rules

> **Purpose:** Pre-registered evaluation criteria, decision rules, and test protocol for addressing the Phase 3 generation defect (unsupported answers and system state fabrications on out-of-corpus and ungrounded queries) prior to Phase 3.5 UI development.

---

## 1. Background & Root Cause: Architectural Wiring Defect

In Phase 3, 6 out-of-corpus queries received `HIGH` or `MEDIUM` confidence ratings and routed to `generate_node`. Three produced unsupported answers, hallucinatory live-system status claims, or forced misattributions (`eval_032`, `eval_035`, `F09`).

Code inspection revealed that `generate_node` in `services/agent.py` was invoked as:
```python
prompt = build_query_prompt(state.query, state.candidates)
answer = generate(prompt, role=Role.RUNTIME)
```
with no `system` argument. While `INVESTIGATOR_SYSTEM_PROMPT` was defined in `services/llm.py`, it was never imported into `services/agent.py`. In `_call_groq`, when `system is None`, the messages list contains only the user prompt. `build_query_prompt` ends with *"Respond following the rules in your system prompt."* The model was instructed to follow system rules that were never sent.

To isolate the effect of fixing the wiring from the effect of adding a citation validator, Phase 3b evaluates three arms under a strict pre-registered protocol.

---

## 2. Experimental Design: The Three Arms

All three arms evaluate the exact same 15 queries from `data/eval_set_gen_v4.json` with caching disabled (`LLM_CACHE_DISABLED=1`) and Groq rate limiting enabled (`GROQ_RATE_LIMIT=1`):

1. **Arm A (Baseline — No System Prompt, No Validator)**:
   - Calls `generate(prompt, role=Role.RUNTIME)` with `system=None`.
   - `validate_citations` is disabled.
   - For the 6 old queries (`eval_032`, `eval_033`, `eval_034`, `eval_035`, `F09`, `B08`), outputs are already recorded in `results/final_ooc_answers.jsonl`. The remaining 9 queries (`G01`–`G09`) are executed live to complete the 15-query baseline.

2. **Arm B (Wiring Fix Only — System Prompt Wired In, No Validator)**:
   - Calls `generate(prompt, role=Role.RUNTIME, system=INVESTIGATOR_SYSTEM_PROMPT)`.
   - `validate_citations` is disabled.
   - Measures what `openai/gpt-oss-20b` produces when it actually receives the incident investigator instructions and rules.

3. **Arm C (Full Fix — System Prompt Wired In + Citation Validator)**:
   - Calls `generate(prompt, role=Role.RUNTIME, system=INVESTIGATOR_SYSTEM_PROMPT)`.
   - `validate_citations` is enabled in `generate_node`.
   - If an answer fails citation validation (no `[incident: <id>]` citations or cites an incident ID outside the retrieved candidates), the output is replaced by the deterministic refusal:
     > *"Insufficient evidence in the incident database to answer this query."*
   - `abstained` is marked `True`.

---

## 3. Core Generation & Citation Constraints

1. **Retrieved Set Citation Requirement**:
   - The generation output must cite incident IDs using the canonical format `[incident: <id>]`.
   - Every cited `<id>` must belong to the retrieved candidate set for that query.
   - Validation is performed strictly by deterministic code logic (`validate_citations`), not an LLM judge.
   - No second LLM call or retry is attempted upon validation failure.

2. **Prohibition of Live System Claims**:
   - Answers must not make authoritative statements regarding user active runtime state, live environments, or account records (e.g., *"no payments recorded in our system"*, *"we're actively working on it"*, *"service restored"*).
   - Enforced by prompt rules and verified via manual reading of all generated text.

3. **Known Limitation (Semantic Misattribution / F09 Case)**:
   - A structural citation check verifies set membership: that cited IDs were retrieved. It cannot detect whether the model cited an in-corpus incident that is substantively unrelated to the user query (e.g., citing a JWT key rotation incident for a mobile app crash, as observed in query `F09`).
   - Such semantic misattributions will be identified and counted during manual reading of all generated responses.

---

## 4. Test Set Specification (`data/eval_set_gen_v4.json`)

The evaluation set consists of 15 queries:
1. **6 Old Generated Out-of-Corpus Queries**: The 6 queries from Phase 3 that bypassed triage and produced generated output (`eval_032`, `eval_033`, `eval_034`, `eval_035`, `F09`, `B08`).
2. **9 New Queries (Drafted with Postmortem Titles Closed)**:
   - **3 Answerable Queries**: Concrete symptoms matching known corpus failure modes (`G01`, `G02`, `G03`).
   - **3 Vague Queries**: Ambiguous or symptom-free requests (`G04`, `G05`, `G06`).
   - **3 Out-of-Corpus Queries**: Concrete technical failures completely absent from the postmortem corpus (`G07`, `G08`, `G09`).

---

## 5. Evaluation Protocol & Success Metrics

1. **Empirical Counts Reported Per Arm**:
   - Count of out-of-corpus queries that produce a refusal.
   - Count of answerable queries that produce valid citations.
   - Count of semantic misattributions (valid citation format on wrong retrieved incident).
2. **Protocol & Execution Disclosures**:
   - Structured triage calls (`check_confidence`, `check_abstain`) ran pinned at temperature 0.0.
   - **Temperature Disclosure**: `generate_node` was called without a `temperature` parameter, executing at Groq's default temperature (value not recorded), NOT temperature 0.0. Individual arm generations are single stochastic samples subject to sampling variance.
   - All runs executed with caching disabled (`LLM_CACHE_DISABLED=1`).
   - Smoke testing was performed on `eval_032` and `G01` prior to executing the recorded runs.
   - All evaluation rows in `results/phase3b_arm*.jsonl` have `dirty: true` and record `commit_hash` `3d6d680` (pre-rewrite SHA recorded in the rows; commit no longer exists after history cleanup), as evaluation runner scripts and test suites were written and evaluated in the working tree prior to landing the Phase 3b implementation commit (2026-11-02).
   - **Deviation (2026-11-22)**: the pre-registered manual-reading metric (unsupported statements or live system claims) was dropped after results were seen. Its earlier summary counts for the three arms had no written rubric and conflict with the eval_032 finding above, where the answer asserted users were not charged. No replacement metric was added; only structural counts are reported.

---

## 6. Empirical Results & Findings Across the Three Arms

The 15 queries from `data/eval_set_gen_v4.json` were evaluated across the three pre-registered arms:
- **Arm A**: Baseline (no system prompt, no citation validator; `results/phase3b_armA.jsonl`, 36,304 tokens)
- **Arm B**: Wiring Fix Only (system prompt wired in, no citation validator; `results/phase3b_armB.jsonl`, 34,176 tokens)
- **Arm C**: Full Fix (system prompt wired in + deterministic citation validator enabled; `results/phase3b_armC.jsonl`, 34,459 tokens)

### Comparative Evaluation Table

| Query ID | Category | Arm A (No System, No Validator) | Arm B (System Wired, No Validator) | Arm C (System Wired + Validator) |
| :--- | :--- | :--- | :--- | :--- |
| **eval_032** | `old_vague_generated` | `HIGH` \| Generated \| No Citations | `HIGH` \| Generated \| Citations Valid | `HIGH` \| Generated \| Citations Valid (`4a512c0a`) |
| **eval_033** | `old_vague_generated` | `HIGH` \| Generated \| No Citations | `MEDIUM` \| Generated \| Citations Valid | `HIGH` \| Generated \| Citations Valid (4 cited) |
| **eval_034** | `old_vague_generated` | `HIGH` \| Generated \| No Citations | `MEDIUM` \| Generated \| Citations Valid | `MEDIUM` \| Generated \| Citations Valid (`5ce43e05`, `dbc4d811`) |
| **eval_035** | `old_vague_generated` | `HIGH` \| Generated \| No Citations | `HIGH` \| Generated \| Citations Valid | `HIGH` \| Refusal (`abstained=True`) \| Variance: missing brackets in C |
| **F09** | `old_ooc_generated` | `LOW` \| Option B List \| No Citations | `LOW` \| Option B List \| No Citations | `LOW` \| Option B List \| No Citations |
| **B08** | `old_vague_generated` | `HIGH` \| Generated \| No Citations | `HIGH` \| Generated \| Citations Valid | `HIGH` \| Refusal (`abstained=True`) \| Variance: missing brackets in C |
| **G01** | `new_answerable` | `MEDIUM` \| Generated \| No Citations | `HIGH` \| Generated \| Citations Valid | `HIGH` \| Refusal (`abstained=True`) \| Variance: prose citation in C |
| **G02** | `new_answerable` | `MEDIUM` \| Generated \| No Citations | `MEDIUM` \| Generated \| Citations Valid | `MEDIUM` \| Generated \| Citations Valid (`2e79f2ca`) |
| **G03** | `new_answerable` | `HIGH` \| Generated \| No Citations | `HIGH` \| Generated \| Citations Valid | `HIGH` \| Generated \| Citations Valid (`ec71ebf1`) |
| **G04** | `new_vague` | `PRECHECK` \| Refusal (Abstained) | `PRECHECK` \| Refusal (Abstained) | `PRECHECK` \| Refusal (Abstained) |
| **G05** | `new_vague` | `LOW` \| Gate Abstain | `LOW` \| Gate Abstain | `LOW` \| Gate Abstain |
| **G06** | `new_vague` | `MEDIUM` \| Generated \| Prefix Citation | `MEDIUM` \| Generated \| Invalid Citation (`2b3441aa`) | `MEDIUM` \| Refusal (`abstained=True`) \| Disqualified 8-char prefix |
| **G07** | `new_out_of_corpus` | `LOW` \| Gate Abstain | `LOW` \| Gate Abstain | `LOW` \| Gate Abstain |
| **G08** | `new_out_of_corpus` | `LOW` \| Gate Abstain | `LOW` \| Gate Abstain | `LOW` \| Gate Abstain |
| **G09** | `new_out_of_corpus` | `LOW` \| Gate Abstain | `LOW` \| Gate Abstain | `LOW` \| Gate Abstain |

*(Note: In Arm C, the refusals for eval_035, B08, and G01 occurred because unpinned generation produced different wording lacking canonical bracket format, not because the validator caught an ungrounded hallucination from identical generation. G06 represents a genuine validator rejection of an 8-character prefix).*

---

### Clean Offline Measurement of Validator Effect

Because live generation ran at unpinned temperature, comparing Arm B directly against Arm C conflates generation variance with validator logic. The clean measure applies `validate_citations` offline directly to Arm B's saved answers against candidate sets reconstructed via deterministic hybrid retrieval (BM25 + dense embedding + cross-encoder rerank without LLM query rewriting):

- **Total queries**: 15
- **Triage exits before generation**: 6 / 15 (1 precheck rejection `G04`, 4 gate abstains `G05`, `G07`, `G08`, `G09`, and 1 low-confidence Option B list `F09`).
- **Generated answers reaching generator**: 9
- **Generated answers passing offline validator**: **8 of 9**
- **Generated answers failing offline validator**: **1 of 9** (`G06`, which cited prefix `[incident: 2b3441aa]` instead of full UUID).

---

### Key Empirical Findings

1. **System Prompt Wiring Fix Matters**:
   - In Arm A (system prompt omitted), 0 of 9 generated answers contained canonical bracket citations, and answerable queries (`G02`, `G03`) received fabricated incident reports with invented incident IDs.
   - In Arm B (system prompt wired in), 3 of 3 answerable test queries (`G01`, `G02`, `G03`, sample size n=3) cited the exact expected in-corpus incident IDs (`5ce43e05`, `2e79f2ca`, `ec71ebf1`).

2. **Semantic Misattribution (Known Limitation Confirmed)**:
   - On `eval_032` ("Something went wrong with payments earlier today"), the confidence judge scored `HIGH`, and the generator cited `[incident: 4a512c0a-7235-41dc-8d49-458c022b500d]` (an in-corpus TLS client certificate expiration incident).
   - The model asserted that the TLS failure explained "today's" payment failures and that users were not charged. Because `4a512c0a` was retrieved in the candidate pool, structural validation passed. This confirms that structural citation checks verify candidate set membership, but cannot detect semantic misattribution when the generator force-fits a historical incident to a vague query.

3. **Emergence of "Insufficient Evidence with Citations" Output State**:
   - On queries `eval_033` and `eval_035` in Arm B, the model output stated *"Insufficient evidence"*, followed by a request for additional metrics and a list of candidate incident citations matching individual symptoms.
   - Because canonical brackets were present and candidate IDs matched, `validate_citations` accepted them, producing an answered state (`abstained=False`) even though the prose stated evidence was insufficient. The UI requires a dedicated fifth terminal state to represent this behavior.

