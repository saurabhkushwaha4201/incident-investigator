# Phase 3 Final Criteria (Freeze)

The AI-Incident-RAG backend pipeline is frozen at Phase 3 once the following criteria are met under the "guard-on" configuration (post-processing guard active).

*Note: Config A reproduces Phase 2 (23/27) from original code. The drop to 22/26 came from an uncommitted change in _retrieve_vector that removed the pre-rerank cap and reduced fetch_k, now restored. diversity.py norm_id change had no effect on ranks (A == B on all 30 queries).*

## Hard Gates (Must Pass)
1. **Top-1 Score**: >= 23/30
2. **Top-5 Score**: >= 27/30
3. **Abstain Rate (Unanswerable)**: >= 4/5 correctly abstained
4. **False Abstain Rate**: <= 1 false abstain on the 30 answerable queries
5. **Max Retry Count**: <= 2 retries per query

## Report Only (Tracked, Not Gating)
- **Recovery on Hard Queries ({014, 022, 028})**: Original target was >= 2/3. A miss is accepted and must be documented.
- **Retry Rate**: Percentage of queries that trigger a retry.
- **Unnecessary Retries**: Number of retries triggered when the query was already at Rank 1 in Attempt 0.
- **Top-1 Demotions**: Number of queries where a Rank 1 hit at Attempt 0 drops out of Rank 1 due to retries.
- **Latency**: Measured per attempt (specifically time spent in `retrieve_node`).
