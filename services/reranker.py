"""
services/reranker.py — Cross-encoder reranking of hybrid retrieval candidates.

Model: cross-encoder/ms-marco-MiniLM-L-6-v2
  - Purpose-built for passage relevance ranking (trained on MS-MARCO QA pairs).
    Not a general-purpose model repurposed for ranking — this is its primary task.
  - CPU-friendly, ~65MB, loads once at module import time (same pattern as
    _embedding_model in embedder.py).
  - Scores query+document jointly in one forward pass — the model can attend to
    fine-grained lexical and mechanistic differences that two independently-encoded
    bi-encoder vectors structurally cannot capture.
    Example: "Redis failed open during a traffic spike" vs "Stripe retried a
    72-hour-old event after idempotency key expiry" — nearly identical bi-encoder
    vectors, clearly separable by a cross-encoder reading both texts together.
  - Deterministic scoring: unlike pgvector cosine distance at boundary cases,
    cross-encoder scores don't flip between runs.

Why not LLM-as-reranker:
  - Cost and latency scale with pool size (30-40 LLM calls, or one giant prompt)
  - LLM relevance judgment varies run-to-run (reintroduces nondeterminism)
  - CrossEncoder is specifically trained for this task; LLM scoring is off-label

Latency: measured in scripts/benchmark_reranker.py at pool-size 40 (worst case).
That number feeds Phase 3's agentic-retry budget decision.
"""
from sentence_transformers import CrossEncoder

# Loaded once at startup. First load downloads ~65MB to HuggingFace cache.
_reranker = CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2")


def rerank(query: str, candidates: list[dict], top_k: int = 5) -> list[dict]:
    """
    Score (query, chunk_text) pairs via cross-encoder and return top_k by score.

    Args:
        query:      The user's incident description query.
        candidates: List of dicts, each with at least {"chunk_text": str, ...}.
                    Typically the output of retrieve_hybrid() — up to 40 chunks.
        top_k:      Number of results to return (default 5, matches Phase 1 k).

    Returns:
        Same dicts as input, with "reranker_score" (float) added, sorted by
        descending score, sliced to top_k.

    Edge cases:
        - Empty candidates → returns [] immediately, no model inference.
        - top_k > len(candidates) → returns all candidates sorted.
        - Tie scores: stable sort (Python's sorted() is stable) so tie order
          matches the candidate input order (vector-hits first, BM25-hits second).
    """
    if not candidates:
        return []

    pairs = [(query, c["chunk_text"]) for c in candidates]
    scores = _reranker.predict(pairs)

    ranked = sorted(zip(candidates, scores), key=lambda x: -x[1])
    return [
        {**c, "reranker_score": float(score)}
        for c, score in ranked[:top_k]
    ]
