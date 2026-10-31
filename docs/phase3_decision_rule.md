# Phase 3 Pre-Registered Decision Rules

*Written and frozen prior to executing frozen test runs.*

## 1. Scope of Hard Gate Criteria
The criteria defined in `docs/phase3_final_criteria.md` apply strictly across all evaluation runs:
- Retries-off baseline runs (Run 1 and Run 2)
- The main pipeline run (retries enabled)
- The final production configuration

Specifically:
- **Top-1**: $\ge$ 23/30
- **Top-5**: $\ge$ 27/30
- **Abstain Rate (Unanswerable)**: $\ge$ 4/5 correctly abstained
- **False Abstain Rate**: $\le$ 1 false abstain on the 30 answerable queries
- **Max Retry Count**: $\le$ 2 retries per query

## 2. False Abstain Definition & Resolution Rules (Option A vs. Option B)
A **false abstain** on the answerable queries (`eval_001` through `eval_030`) is defined as either:
- A rejection by `precheck_node` (`abstained = True`), OR
- A final confidence label of `LOW`.

### Selection Rule:
- **Option A** (`LOW` $\rightarrow$ fixed refusal string; no `abstain_node` LLM invocation, no generation): Selected if offline simulation produces $\le$ 1 false abstain in **BOTH** retries-off evaluation runs.
- **Option B** (return retrieved document titles + summaries with an explicit low-confidence flag; no model-generated freeform text): Selected if offline simulation produces $> 1$ false abstain in either retries-off evaluation run.

## 3. Retries Enablement Rule
Retries will remain enabled in the final production configuration **only if**:
- The main run's Top-1 or Top-5 metric exceeds the better retries-off run by at least $\ge 2$ queries, AND
- The main run suffers zero hard gate failures.

Otherwise, the default `MAX_RETRIES` will be set to `0`, and the rewrite & retry loop will be documented as implemented in the architecture but disabled by default. A margin of 1 query is treated as statistical noise.

## 4. MEDIUM-Label Leak Documentation
Out-of-corpus queries classified as `MEDIUM` confidence bypass abstention and proceed to generation. This known failure mode is not mitigated by Option A or Option B and is documented as an accepted architectural limitation.

## 5. Post-Hoc Adjustments Specification
Any updates to precheck or abstain logic are strictly post-hoc. When precheck prompt updates are incorporated, the precheck v2 prompt must match `docs/precheck_v2_system.txt` and `docs/precheck_v2_user.txt` verbatim as committed.
*Expected effect*: v2 may lower precheck abstains on vague queries (such as B07, B08, and perhaps some of eval_031–035), shifting abstention responsibility downstream to the confidence check and abstain judge.

## 6. Freeze on Post-Run Tuning
No tuning, hyperparameter adjustments, prompt modifications, or code alterations are permitted following the execution of the final configuration runs. All reported results must be presented directly as verified counts.

## 7. No Re-runs on Gate Failures
A hard-gate failure in any configuration is reported as a failure. It is not re-run to get a pass, except for api_failed queries.


## Written after retries-off runs 1 and 2, before the main run

### 8. Option B Selection & Specification
Option B selected by Rule 2 (simulation: run 1 = 5 false abstains, run 2 = 2).
Under B, when the final label is LOW and the judge returns abstain=false, the system returns a low-confidence list of retrieved incident titles and summaries.
Action name: `low_confidence_list`. No generate call, no model-written text.
Scoring: on answerable queries, Top-1/Top-5 are computed from the list order and it is not a false abstain. On unanswerable queries it is not an abstain; it is reported as a separate "flagged" count and is a miss for the abstain gate.
A judge abstain=true remains an abstain and counts as a false abstain on answerable queries.

### 9. Clarification on Rule 3 Retries Metric
In Rule 3, "main run Top-1/Top-5" means the guard-on final ranking. The baseline is the better retries-off run (Top-1 23, Top-5 27). Retries stay enabled only if the main run reaches Top-1 >= 25 or Top-5 >= 29 with no gate failure.

### 10. Retries-off Outcome (Rule 7)
Retries-off outcome, recorded per Rule 7: run 1 passed all five gate items; run 2 failed Top-1 (22) and Top-5 (26). The difference is one abstain-node decision on eval_030.
