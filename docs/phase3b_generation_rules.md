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
   - Count of answers containing unsupported statements or live system claims (identified by manual reading).
   - Count of semantic misattributions (valid citation format on wrong retrieved incident).
2. **Strict Protocol**:
   - All runs executed once per query at temperature 0 with `LLM_CACHE_DISABLED=1`.
   - No post-hoc prompt tweaking or selective exclusion of queries.
   - All failures reported directly as failures.
