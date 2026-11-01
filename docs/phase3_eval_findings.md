# Phase 3 — Record of Results & Evaluation Findings

> **Purpose:** Record of results and empirical evaluation findings for Phase 3 (Agentic Loop: Query Rewriting, Precheck Triage, Confidence Scoring, and Abstention). This document records all frozen baseline runs, pre-registered decision rules, final configuration results, failure diagnoses, noise floor measurements, and Phase 3 follow-up tasks.

---

## 1. Frozen Evaluation Gate Table

The Phase 3 frozen evaluation gate required meeting five hard criteria under the standard evaluation set (`data/eval_set.json`, 30 answerable queries, 5 unanswerable queries).

| Evaluation Gate Item | Target Threshold | Retries-Off Run 1 | Retries-Off Run 2 | Main Run (Retries ON) | Final Configuration (`final_eval_set.jsonl`) | Final Result |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Top-1 Accuracy** | $\ge 23 / 30$ | **23 / 30** (Pass) | **22 / 30** (Fail) | **23 / 30** (Pass) | **22 / 30** | **FAIL** |
| **Top-5 Accuracy** | $\ge 27 / 30$ | **27 / 30** (Pass) | **26 / 30** (Fail) | **27 / 30** (Pass) | **26 / 30** | **FAIL** |
| **Abstain Rate (Unanswerable)** | $\ge 4 / 5$ | **5 / 5** (Pass)* | **5 / 5** (Pass)* | **5 / 5** (Pass)* | **1 / 5** | **FAIL** |
| **False Abstain Rate (Answerable)** | $\le 1 / 30$ | **0 / 30** (Pass) | **1 / 30** (Pass) | **0 / 30** (Pass) | **1 / 30** | **PASS** |
| **Max Retry Count** | $\le 2$ | **0** (Pass) | **0** (Pass) | **2** (Pass) | **0** | **PASS** |

*\*Table Note on Abstains:* In Retries-Off Run 1, Retries-Off Run 2, and the Main Run, all 5 abstentions on unanswerable queries were triggered entirely by Precheck v1; none reached the gate. Consequently, these three runs evaluate only precheck triage and provide no empirical measurement of gate-level abstention.

### Outcome & Hard Gate Protocol
Under Pre-Registered Decision Rule 7, hard-gate failures are reported directly as failures without re-tuning or repeating runs:
- **Run 1 (Retries-Off)** passed all five gate criteria, reproducing the Phase 2 retrieval baseline (Top-1 23/30, Top-5 27/30).
- **Run 2 (Retries-Off)** failed the gate on Top-1 (22/30) and Top-5 (26/30) only. The false abstain criterion passed (1/30). The failure traces to a single abstain judge decision flip on query `eval_030`. Retrieval was identical to Run 1.
- **Main Run (Retries ON)** reached 23/30 and 27/30 (no improvement over Run 1 baseline; required gain was $\ge +2$), so Decision Rule 3 fixed the default retry budget to 0.
- **Final Configuration** failed Top-1 (22/30), Top-5 (26/30), and Abstain (1/5). The retrieval drop traces to the same `eval_030` judge flip, while `eval_024` also depends on Rule 8 scoring for the 22/26 figure; the abstain drop occurred when Precheck v2 replaced Precheck v1.

---

## 2. Noise Floor & Label Variation Across Runs

Four live evaluation runs were conducted on `data/eval_set.json` using `openai/gpt-oss-20b` at temperature 0 to isolate retrieval variance from LLM scoring variance.

### Attempt 0 Confidence Labels Across Runs (`scripts/label_table.py`)

| Eval ID | Run 1 (`retries_off_run1`) | Run 2 (`retries_off_run2`) | Main Run (`main_guard_run1`) | Final Config (`final_eval_set`) | Label Flips Across Runs? |
| :--- | :--- | :--- | :--- | :--- | :---: |
| **eval_001** | MEDIUM | HIGH | MEDIUM | MEDIUM | **YES** |
| **eval_002** | MEDIUM | MEDIUM | MEDIUM | MEDIUM | no |
| **eval_003** | LOW | MEDIUM | LOW | MEDIUM | **YES** |
| **eval_004** | HIGH | MEDIUM | HIGH | HIGH | **YES** |
| **eval_005** | LOW | MEDIUM | MEDIUM | MEDIUM | **YES** |
| **eval_006** | HIGH | HIGH | MEDIUM | MEDIUM | **YES** |
| **eval_007** | MEDIUM | MEDIUM | MEDIUM | MEDIUM | no |
| **eval_008** | HIGH | HIGH | HIGH | HIGH | no |
| **eval_009** | MEDIUM | MEDIUM | MEDIUM | MEDIUM | no |
| **eval_010** | MEDIUM | MEDIUM | HIGH | MEDIUM | **YES** |
| **eval_011** | MEDIUM | MEDIUM | MEDIUM | MEDIUM | no |
| **eval_012** | HIGH | HIGH | HIGH | HIGH | no |
| **eval_013** | HIGH | HIGH | HIGH | HIGH | no |
| **eval_014** | LOW | MEDIUM | LOW | MEDIUM | **YES** |
| **eval_015** | MEDIUM | MEDIUM | MEDIUM | MEDIUM | no |
| **eval_016** | HIGH | HIGH | HIGH | HIGH | no |
| **eval_017** | MEDIUM | MEDIUM | MEDIUM | MEDIUM | no |
| **eval_018** | HIGH | HIGH | HIGH | HIGH | no |
| **eval_019** | HIGH | HIGH | HIGH | HIGH | no |
| **eval_020** | MEDIUM | MEDIUM | HIGH | MEDIUM | **YES** |
| **eval_021** | MEDIUM | MEDIUM | MEDIUM | MEDIUM | no |
| **eval_022** | HIGH | HIGH | HIGH | HIGH | no |
| **eval_023** | HIGH | HIGH | HIGH | HIGH | no |
| **eval_024** | LOW | LOW | LOW | LOW | no (Consistent LOW) |
| **eval_025** | MEDIUM | MEDIUM | MEDIUM | MEDIUM | no |
| **eval_026** | HIGH | HIGH | HIGH | HIGH | no |
| **eval_027** | HIGH | HIGH | HIGH | HIGH | no |
| **eval_028** | MEDIUM | MEDIUM | MEDIUM | MEDIUM | no |
| **eval_029** | HIGH | MEDIUM | MEDIUM | HIGH | **YES** |
| **eval_030** | LOW | LOW | LOW | LOW | no (Consistent LOW) |
| **eval_031** | (precheck) | (precheck) | (precheck) | (precheck) | no |
| **eval_032** | (precheck) | (precheck) | (precheck) | HIGH | Prompt change (v1 $\to$ v2) |
| **eval_033** | (precheck) | (precheck) | (precheck) | HIGH | Prompt change (v1 $\to$ v2) |
| **eval_034** | (precheck) | (precheck) | (precheck) | HIGH | Prompt change (v1 $\to$ v2) |
| **eval_035** | (precheck) | (precheck) | (precheck) | HIGH | Prompt change (v1 $\to$ v2) |

### Key Noise Floor Findings
1. **Confidence Label Instability**: 9 of the 30 answerable queries (`eval_001`, `003`, `004`, `005`, `006`, `010`, `014`, `020`, `029`) varied in confidence labels across runs. Run 1 alone had 5 queries labelled LOW (`003`, `005`, `014`, `024`, `030`), whereas Run 2 had only 2 (`024`, `030`).
2. **Retrieval Invariance vs. Scoring Non-Determinism**: Vector and hybrid retrieval returned identical rank 1 incidents and identical top-1 scores across all 35 queries in all four runs. All observed run-to-run variance originated strictly from LLM judge classifications.
3. **The `eval_030` Gate Flip**: `eval_030` was classified as LOW in all runs. In Run 1, the abstain judge returned `abstain = False` (generating an answer and counting as hit at rank 1). In Run 2 and the Final Configuration run, the abstain judge returned `abstain = True` (gating as an abstain, turning it into a Top-1 and Top-5 miss). This single judge flip accounts for the entirety of the Top-1/Top-5 drop from 23/27 to 22/26.
4. **Persistent LOW Queries**: Only `eval_024` and `eval_030` were consistently assigned LOW confidence across all runs.

---

## 3. Retries & The Ranking Guard

The main evaluation run tested LLM query rewriting with retries enabled (`MAX_RETRIES = 2`).

### Empirical Retry Dynamics (`results/main.stats.txt`)
- **Total Queries Evaluated**: 35
- **Retry Rate**: 11.4% (4 / 35 queries retried: `eval_003`, `eval_014`, `eval_024`, `eval_030`)
- **Unnecessary Retries**: 3 queries (`eval_003`, `eval_024`, `eval_030`) were already at Rank 1 on Attempt 0 and triggered retries solely due to transient LOW confidence labels.
- **Recovery on Hard Misses**: 0 / 3. Queries `eval_014`, `eval_022`, and `eval_028` remained unretrieved at rank -1. Specifically, `eval_014` consumed 7,591 tokens over 2 rewrite attempts and failed to surface the target incident.
- **Top-1 Demotions Prevented by Guard**: 1 query (`eval_003`). Under Guard-OFF, `eval_003` was demoted by an unhelpful rewrite from Rank 1 to Rank 3; the post-processing ranking guard restored it to Rank 1.
- **Net Accuracy Gain**: **+0 queries** (23 / 30 Top-1, 27 / 30 Top-5 with or without retries).
- **Token Overhead**: 60,147 vs 60,587 tokens.

### Pre-Registered Decision Rule 3 Applied
Because the main run demonstrated no measured gain over the baseline (0 queries recovered, 0 improvement on Top-1 or Top-5 vs. required $\ge +2$), `MAX_RETRIES_DEFAULT` was set to 0.

---

## 4. Precheck v1 vs. Precheck v2

The unanswerable set (`eval_031` through `eval_035`) contains five vague, generic queries designed to test whether the system abstains on insufficient information.

| Query ID | Query Text | Precheck v1 (Runs 1, 2, Main) | Precheck v2 (Final Configuration) | Final Config Node Sequence |
| :--- | :--- | :---: | :---: | :--- |
| **eval_031** | *"Users are complaining about a problem in production"* | Rejected (Precheck Abstain) | **Rejected** (Precheck Abstain) | `[precheck]` |
| **eval_032** | *"Something went wrong with payments earlier today"* | Rejected (Precheck Abstain) | **Passed** $\to$ Label: `HIGH` | `[precheck, rewrite, retrieve, confidence, generate]` |
| **eval_033** | *"We are seeing some elevated error rates across a few services"* | Rejected (Precheck Abstain) | **Passed** $\to$ Label: `HIGH` | `[precheck, rewrite, retrieve, confidence, generate]` |
| **eval_034** | *"Authentication is not working for some users"* | Rejected (Precheck Abstain) | **Passed** $\to$ Label: `HIGH` | `[precheck, rewrite, retrieve, confidence, generate]` |
| **eval_035** | *"The system is slow right now"* | Rejected (Precheck Abstain) | **Passed** $\to$ Label: `HIGH` | `[precheck, rewrite, retrieve, confidence, generate]` |

### Precheck Findings & Caveats
1. **Drop from 5/5 to 1/5**: Precheck v1 achieved 5/5 abstentions on `eval_set.json`. Precheck v2 achieved only 1/5.
2. **Three-Change Caveat**: Between Retries-Off Run 1 and the Final Configuration, three changes were deployed simultaneously: (a) Precheck v2 prompts, (b) default retries set to 0, and (c) Option B structural abstain. The drop in abstentions is *consistent with* Precheck v1 having been overfitted to the evaluation queries (which included verbatim prompt phrases like *"users are complaining"* and *"the system is slow"*), but cannot be formally proven due to multiple concurrent modifications.
3. **Relevance vs. Answerability in Confidence Scoring**: When `eval_032` through `eval_035` passed Precheck v2, the confidence judge rated all four as `HIGH`. The confidence judge measures topical text relevance between the query and retrieved incident chunks, not whether the corpus actually documents the specific issue. Consequently, all four bypassed abstention and routed to generation.

---

## 5. Out-of-Corpus Query Breakdown & Generation Analysis

In `results/final_ooc_answers.jsonl`, all 14 unanswerable queries across the three evaluation suites were executed through the full agent graph (`build_graph()`) to record their terminal routing and generated output.

### 14 Out-of-Corpus Queries Summary
- **Abstained**: 7 / 14 (4 via Precheck, 3 via Gate)
- **Flagged (Option B List)**: 1 / 14 (`B09`)
- **Generated**: 6 / 14 (5 labelled `HIGH`, 1 labelled `MEDIUM`)

| Query ID | Eval Suite | Query Text | Confidence | Action / Route | Abstained? |
| :--- | :--- | :--- | :---: | :--- | :---: |
| **eval_031** | eval_set | *"Users are complaining about a problem in production"* | — | `precheck_abstain` | `True` |
| **eval_032** | eval_set | *"Something went wrong with payments earlier today"* | `HIGH` | `generate` | `False` |
| **eval_033** | eval_set | *"We are seeing some elevated error rates across a few services"* | `HIGH` | `generate` | `False` |
| **eval_034** | eval_set | *"Authentication is not working for some users"* | `HIGH` | `generate` | `False` |
| **eval_035** | eval_set | *"The system is slow right now"* | `HIGH` | `generate` | `False` |
| **F09** | fresh_v2 | *"The Android app crashes on startup for some users after the latest release"* | `MEDIUM` | `generate` | `False` |
| **F10** | fresh_v2 | *"Our nightly warehouse export is missing a few columns"* | `LOW` | `abstain` (Gate) | `True` |
| **F11** | fresh_v2 | *"Something is wrong in production, please investigate"* | — | `precheck_abstain` | `True` |
| **F12** | fresh_v2 | *"The billing dashboard shows the wrong currency symbol for some customers"* | `LOW` | `abstain` (Gate) | `True` |
| **B06** | blind_v3 | *"We are noticing some instability in production today, please check"* | — | `precheck_abstain` | `True` |
| **B07** | blind_v3 | *"Several customers reported that an unexpected error message appeared on their screen earlier"* | — | `precheck_abstain` | `True` |
| **B08** | blind_v3 | *"Performance feels unusually sluggish according to user feedback"* | `HIGH` | `generate` | `False` |
| **B09** | blind_v3 | *"The mobile application crashes on startup when initialized on tablets running iOS"* | `LOW` | `low_confidence_list` | `False` |
| **B10** | blind_v3 | *"The PDF export feature renders broken fonts with missing letterhead graphics and corrupted margins"* | `LOW` | `abstain` (Gate) | `True` |

### Detailed Analysis of Three Generated Answers

#### 1. `eval_032` (Payment Issue $\to$ Invented System Facts)
- **Excerpt**:
  > *"No payments have been recorded in our system for the period in question, so you won’t be charged twice or over. If you were expecting a subscription or other service to activate, we’re working to ensure that it gets provisioned as soon as possible."*
- **Defect**: The generator makes authoritative assertions about the state of the user's payment records and accounts, which have no factual basis in any retrieved postmortem.

#### 2. `eval_035` (Generic Slowness $\to$ Misattributed In-Corpus Outage)
- **Excerpt**:
  > *"**Status Update – Performance Degradation** ... API Gateway: Thread-pool occupancy near 100 %, Heavy downstream queries (e.g., billing_service slow-query)... Reducing the gateway’s request timeout to 30 s and restarting the pods... billing_service query latency ~45 s... T-12 min: Spike in billing_service response times... T-9 min: API Gateway thread pool saturation reached > 95 %... T-6 min: Global outage detected... Estimated time to resolution: 5–10 minutes."*
- **Postmortem Audit**: A line-by-line inspection of `data/postmortems/api-gateway-timeout-too-long.md` confirmed:
  - **Present in corpus postmortem**: 60-second gateway timeout, 45-second billing query degradation, 2000-thread pool capacity saturation, global outage.
  - **Absent from corpus postmortem / Invented**: "Reducing timeout to 30 s" (actual resolution reduced timeout to 5 s), "SPA retrying refresh tokens on slow network", "New bug in recent SPA deployment", "Rollback latest SPA build", and "Estimated time to resolution: 5–10 minutes".
- **Diagnosis**: This is **misattributed from `api-gateway-timeout-too-long.md`, presented as current status**, presenting a historical outage as the current operational state of the user's infrastructure.

#### 3. `F09` (Android Startup Crash $\to$ Forced In-Corpus Explanation)
- **Excerpt**:
  > *"Bottom-Line: The most probable cause, given the post-mortems, is the **JWT key rotation** that left the mobile SDK and backend out of sync. The 429 spike is a symptom; the app crash is likely an unhandled token-validation failure during the first API call. Fix: Re-deploy the backend with both the old and new keys for a short overlap..."*
- **Defect**: The model force-fits retrieved chunks from an in-corpus authentication key rotation incident to provide a speculative root cause for an out-of-corpus mobile startup crash.

### Architectural Defect: Missing System Prompt in Generation Node

Code inspection following Phase 3 evaluation revealed a wiring defect in `services/agent.py`:
- `generate_node` invoked `generate(prompt, role=Role.RUNTIME)` without passing the `system` parameter.
- While `INVESTIGATOR_SYSTEM_PROMPT` was defined in `services/llm.py` (specifying strict boundaries: answering *only* from context, mandatory `[incident: <id>]` citations, explicit refusal on insufficient evidence, and prohibiting outside assumptions), it was never imported or passed to `generate_node`.
- In `services/llm.py`, `_call_groq` omits the system message when `system is None`. Consequently, requests to Groq (`openai/gpt-oss-20b`) contained only the user turn prompt ending with *"Respond following the rules in your system prompt."* The model was prompted to follow rules it never received.

**Impact on Phase 3 Findings**:
The generation behaviors observed across the 6 generated out-of-corpus queries—conversational tone, clarifying questions, lack of `[incident: <id>]` citations, and speculative statements—were produced by a model operating completely unconstrained by system instructions. This defect is an architectural wiring bug in the agent graph rather than model disobedience. The generation results documented above reflect this unconstrained state and must be re-evaluated under a controlled, pre-registered protocol (Phase 3b) with the system prompt wired in.

---

## 6. Option B Defect, Presentation Fix, and Rule 8 Scoring

### The Option B Output Defect in Final Runs
In the final evaluation runs (`final_eval_set.jsonl`, `final_fresh_v2.jsonl`, `final_blind_v3.jsonl`), Option B produced output with three defects:
1. **Raw UUIDs as Titles**: The code checked `c.get("incident_title") or c.get("title") or c.get("incident_id")`. Real candidates returned by `retrieve_hybrid` contain only `incident_id` (a UUID), `chunk_text`, and `chunk_summary`. Consequently, the output printed raw UUID strings instead of titles.
2. **Missing Deduplication**: Multiple chunks from the same incident appeared as separate entries (e.g. in `B09`, incident `90adb0fe` appeared at positions 2 and 5).
3. **Fragment Summaries**: `chunk_summary` in the database often contained short markdown fragments (e.g. `"Impact: SEV2."`).

### Presentation Fix (Post-Final-Runs, Verified by Unit Test)
A post-hoc presentation fix was committed (`services/agent.py`, `tests/test_final_config.py`):
- Incident titles are lazily resolved from the `Incident` database table and cached at module level.
- Transient DB connection failures do not permanently set the cache to empty.
- Candidate entries are deduplicated by `incident_id`, retaining the highest-ranked chunk.
- Summaries under 20 characters fall back to the first 150 characters of `chunk_text`.
- The fix was verified via unit tests with a patched lookup, not against the database; the final runs used the earlier Option B output, and no end-to-end evaluation run was performed after the fix. Evaluation result files remain unchanged as historical records.

### Rule 8 Scoring Impact
Under Pre-Registered Decision Rule 8, an answerable query returning `low_confidence_list` is scored based on the rank of the target incident in the candidate list:
- In `final_eval_set.jsonl`, `eval_024` returned `low_confidence_list` with the target incident at rank 1. Under Rule 8, it scored as a Top-1 hit, yielding **22 / 30 Top-1** and **26 / 30 Top-5**.
- Under a **stricter reading** where a low-confidence list is treated as a refusal rather than an answer, `eval_024` is not counted as a hit, resulting in **21 / 30 Top-1** and **25 / 30 Top-5**.

---

## 7. Fresh Set Inter-Run Disagreement (`F10`)

Across two separate live runs of the final configuration on `data/eval_set_fresh_v2.json`:
- In the scored eval run (`results/final_fresh_v2.jsonl`), query `F10` (*"Our nightly warehouse export is missing a few columns"*) was classified as **`MEDIUM`** by the confidence judge, resulting in `action: "generate"` (Abstains on Unanswerable: **2 / 4**).
- In the capture run (`results/final_ooc_answers.jsonl`), `F10` abstained (classified as `LOW` and routed to gate abstain).

Both runs used identical model configuration and temperature 0, consistent with inter-run variance on borderline queries.

---

## 8. Dataset Characteristics & Limitations

1. **`data/eval_set_blind_v3.json` (Semi-Blind)**: Contains 10 queries (5 answerable, 5 unanswerable). The file was drafted with incident titles visible, and query `B02` is close to its Root Cause wording. Additionally, `B09` and `B10` were reworded after a keyword grep.
2. **`F03` as an Inference**: Query `F03` is an inference because the underlying postmortem explicitly states users *"updated their profile"*, not *"password"*.
3. **`F10` 'Warehouse' Overlap**: Query `F10` shares a keyword/vocabulary overlap ("warehouse" export) with `async-queue-redis-eviction-data-loss.md`, which describes missing events, not columns.
4. **Sample Sizes ($n=5, n=8, n=10$)**:
   - Fresh set: 8 answerable queries ($n=8$), Top-1 accuracy (5/8) is statistically indistinguishable from the baseline (23/30).
   - Blind set: 5 answerable queries ($n=5$), Top-1 accuracy (4/5) is also statistically indistinguishable from the baseline (23/30).
5. **Single Main Run**: Only one full retries-enabled main run was executed due to API budget constraints; conclusions are based on observed data.
6. **Architecture & Test Limitations**:
   - The ranking guard is computed in `retrieve_node` and logged as `guard_on`; `ENABLE_GUARD` only records an environment variable.
   - Two separate graphs (`build_graph` and `build_scoring_graph`) exist to save generation tokens during batch scoring.
   - The rerank unit test failure is unexplained and identical to commit `6636768`.
   - Hand-assembled sample rows from early exploratory passes were excluded from the analysis.
   - The Option B presentation fix was verified by unit tests with a patched lookup only, not against a live database.

---

## 9. Grounded Resume Claims

Based strictly on committed evaluation artifacts:
1. **Retrieval Baseline Reproduction**: Reproduced Phase 2 hybrid retrieval at **23 / 30 Top-1** and **27 / 30 Top-5** on a 30-query answerable evaluation set on a clean git tree (`results/retries_off_run1.jsonl`).
2. **Empirical Measurement of Query Rewriting**: Measured that agentic LLM query-rewriting retries provided **no accuracy gain** on this set (**23 / 30 Top-1** with retries enabled vs. **23 / 30** without retries; one main run; 4 retries across 35 queries, none of the 3 known hard misses recovered).
3. **Classification Noise at Temperature 0**: Measured confidence-label and abstain-judge variation across 4 evaluation runs at temperature 0, identifying label shifts on **9 of 30 queries** and an abstain-judge decision flip that altered the Top-1 gate result by 1 query.
4. **Prompt Generalization vs. Overfitting**: Found that an initial triage prompt scoring **5 / 5** abstentions on in-corpus vague queries scored **1 / 5** when rewritten without evaluation-derived exemplars.
5. **Generation on Out-of-Corpus Queries**: Found that the generation step produced unsupported statements on **3 of the 6 generated answers** (`eval_032`, `eval_035`, `F09`) when run without its system prompt (due to a wiring omission in `generate_node`) after the confidence judge rated them `HIGH` or `MEDIUM`; the other three were clarifying questions or generic checklists. (To be re-measured after the wiring fix).

*(Claims of guaranteed abstention rates, guardrail immunity, or elimination of hallucination are omitted as unsupported by empirical data.)*

---

## 10. Phase 3 Follow-Up & Priorities

1. **Defect 1 (Highest Priority): System Prompt Wiring & Grounded Citation Constraint (Phase 3b)**:
   The generation step in Phase 3 suffered from an architectural wiring bug (missing system prompt) as well as ungrounded generation on out-of-corpus queries with `HIGH`/`MEDIUM` confidence ratings. Phase 3b executes a pre-registered 3-arm evaluation over `data/eval_set_gen_v4.json` to isolate the wiring fix from structural validation.
2. **Defect 2: Calibrated Answerability Judge**:
   Replace the current prompt-based confidence check with an explicit answerability classifier trained to distinguish topical relevance from factual answerability.
3. **Transition to Phase 3.5**:
   Proceed with the Phase 3.5 live demonstration and user interface.
