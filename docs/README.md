# Documentation Index

Index of retained specification, pre-registration, and findings files in `docs/` (`git ls-files docs/` after cleanup):

| File | Phase | Role | Cited by |
|---|---|---|---|
| [`architecture.md`](architecture.md) | Phase 0+ | Canonical Tollgate service names, ingestion rules, and architecture constraints | `README.md`, [`postmortem_template.md`](postmortem_template.md) |
| [`postmortem_template.md`](postmortem_template.md) | Phase 0+ | Required markdown section headers for Phase 2 header chunker | `README.md` |
| [`phase1_eval_findings.md`](phase1_eval_findings.md) | Phase 1 | Baseline naive vector retrieval findings | `README.md` |
| [`phase2_eval_findings.md`](phase2_eval_findings.md) | Phase 2 | Hybrid BM25 + vector + cross-encoder retrieval findings | `README.md`, [`phase3_plan.md`](phase3_plan.md) |
| [`phase2_improvement_rules.md`](phase2_improvement_rules.md) | Phase 2 | Candidate A pre-registration, pool diagnosis, and accepted retrieval results | `README.md`, [`resume_claims.md`](resume_claims.md) |
| [`phase3_plan.md`](phase3_plan.md) | Phase 3 | Phase 3 agentic architecture plan and latency budget | [`phase2_eval_findings.md`](phase2_eval_findings.md), [`phase3_build_decisions.md`](phase3_build_decisions.md), `scripts/benchmark_reranker_summary.py` |
| [`phase3_build_decisions.md`](phase3_build_decisions.md) | Phase 3 | Implementation design decisions and file checklist | `scripts/backfill_chunk_summaries.py` |
| [`phase3_final_criteria.md`](phase3_final_criteria.md) | Phase 3 | Frozen hard-gate thresholds for Phase 3 evaluation | [`phase3_decision_rule.md`](phase3_decision_rule.md) |
| [`phase3_decision_rule.md`](phase3_decision_rule.md) | Phase 3 | Pre-registered Phase 3 pass/fail and retry rules | — |
| [`precheck_v2_notes.md`](precheck_v2_notes.md) | Phase 3 | Pre-registration design notes and predicted risks for Precheck v2 (added in the pre-registration commit, 2026-10-31) | — |
| [`precheck_v2_system.txt`](precheck_v2_system.txt) | Phase 3 | Precheck v2 system prompt (added in the pre-registration commit, 2026-10-31) | [`phase3_decision_rule.md`](phase3_decision_rule.md), [`precheck_v2_notes.md`](precheck_v2_notes.md) |
| [`precheck_v2_user.txt`](precheck_v2_user.txt) | Phase 3 | Precheck v2 user prompt template (added in the pre-registration commit, 2026-10-31) | [`phase3_decision_rule.md`](phase3_decision_rule.md), [`precheck_v2_notes.md`](precheck_v2_notes.md) |
| [`phase3_eval_findings.md`](phase3_eval_findings.md) | Phase 3 | Frozen gate results, noise floor, Precheck v1 vs. v2, and out-of-corpus findings | `README.md`, [`resume_claims.md`](resume_claims.md) |
| [`phase3b_generation_rules.md`](phase3b_generation_rules.md) | Phase 3b | Pre-registered 3-arm generation and citation-validator evaluation | `README.md`, [`resume_claims.md`](resume_claims.md) |
| [`ragas_rules.md`](ragas_rules.md) | Phase 4 | Pre-registered RAGAS protocol, smoke amendments, and 12-query per-row results | `README.md`, [`resume_claims.md`](resume_claims.md), `scripts/run_ragas.py` |
| [`resume_claims.md`](resume_claims.md) | All | Condensed claims traced to committed result files and findings docs | `README.md`, [`phase3_eval_findings.md`](phase3_eval_findings.md) |
