# Precheck Node Prompt Specification & Design Notes (v2)

## Purpose
The precheck node performs early classification on inbound queries to identify completely vague, content-free queries before executing retrieval or invoking downstream reasoning models. It preserves retrieval and LLM budgets by fast-failing only unanswerable queries lacking any technical context or observable symptoms.

## Design Constraints
- Rejects **only** queries with no identifiable symptom, failure condition, observable behavior, or technical component.
- Accepts any query providing at least one concrete user-visible symptom, behavioral anomaly, failure mode, or system context.
- Contains zero phrases, keywords, or examples drawn from baseline or evaluation sets.
- Plain-text prompt strings are maintained separately in:
  - `docs/precheck_v2_system.txt`
  - `docs/precheck_v2_user.txt`
- Strict JSON output matching the required downstream schema.

## Known Risks & Expected Effects
- The prompt instructs: *"If uncertain, default to true"* and adopts broad true-criteria (*"any concrete observable behavior... or specific condition"*).
- Expected effect: v2 may lower precheck abstains on vague queries (such as B07, B08, and perhaps some of eval_031–035), shifting abstention responsibility downstream to the confidence check and abstain judge.
