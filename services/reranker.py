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

Latency:
  rerank()            — measured in scripts/benchmark_reranker.py (~2126ms on real corpus)
  rerank_by_summary() — measured in scripts/benchmark_reranker_summary.py (Step 2 target)
"""
import os
from typing import Optional, Dict
from sentence_transformers import CrossEncoder

# Loaded once at startup. First load downloads ~65MB to HuggingFace cache.
# Shared by both rerank() and rerank_by_summary() — one model instance, not two.
_reranker = CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2")

_INCIDENT_TITLE_CACHE: Optional[Dict[str, str]] = None


def _get_incident_title(incident_id: str) -> Optional[str]:
    global _INCIDENT_TITLE_CACHE
    if _INCIDENT_TITLE_CACHE is None:
        from db.database import SessionLocal
        from models.db_models import Incident
        db = SessionLocal()
        try:
            incidents = db.query(Incident.id, Incident.title).all()
            _INCIDENT_TITLE_CACHE = {
                str(i.id).strip().lower().replace('\u2011', '-'): i.title
                for i in incidents
            }
        finally:
            db.close()
    norm = incident_id.strip().lower().replace('\u2011', '-')
    return _INCIDENT_TITLE_CACHE.get(norm)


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

    enable_candidate_a = os.getenv("ENABLE_CANDIDATE_A", "1") in ("1", "true", "True")
    if enable_candidate_a:
        pairs = []
        for c in candidates:
            iid = str(c.get("incident_id", "")).strip().lower()
            title = _get_incident_title(iid) if iid else None
            text = f"{title}. {c['chunk_text']}" if title else c["chunk_text"]
            pairs.append((query, text))
    else:
        pairs = [(query, c["chunk_text"]) for c in candidates]

    scores = _reranker.predict(pairs)

    ranked = sorted(zip(candidates, scores), key=lambda x: -x[1])
    return [
        {**c, "reranker_score": float(score)}
        for c, score in ranked[:top_k]
    ]


# =============================================================================
# Phase 3 — summary-based reranking
# =============================================================================

def rerank_by_summary(query: str, candidates: list[dict], top_k: int = 5) -> list[dict]:
    """
    Score (query, chunk_summary) pairs via cross-encoder and return top_k by score.

    Phase 3 replacement for rerank() inside the agentic loop. Identical ranking
    logic but scores against chunk_summary (~103 chars mean) instead of chunk_text
    (~336 chars mean), reducing cross-encoder input length ~3x.

    Why this matters for latency:
        Cross-encoder inference cost scales non-linearly with input token count
        (O(n^2) attention). Phase 2 measured ~2126ms mean retrieval latency with
        full chunk_text. The Phase 3 target is ~600-900ms using summaries.
        Step 2 of the build order: MEASURE this against the real eval corpus
        (scripts/benchmark_reranker_summary.py) before building anything that
        depends on the projection.

    Fallback:
        If chunk_summary is None for a candidate (row added before backfill ran),
        falls back silently to chunk_text. Should not happen post-backfill.

    Args:
        query:      The (possibly rewritten) query string.
        candidates: List of dicts from retrieve_hybrid(), each must have at least
                    {"chunk_text": str, ...}. chunk_summary is used if present.
        top_k:      Number of results to return (default 5).

    Returns:
        Same dicts as input, with "reranker_score" (float) added, sorted by
        descending score, sliced to top_k.
    """
    if not candidates:
        return []

    pairs = [
        (query, c.get("chunk_summary") or c["chunk_text"])
        for c in candidates
    ]
    scores = _reranker.predict(pairs)

    ranked = sorted(zip(candidates, scores), key=lambda x: -x[1])
    return [
        {**c, "reranker_score": float(score)}
        for c, score in ranked[:top_k]
    ]
