"""
services/retrieval.py — Postmortem chunk retrieval (Phase 1 + Phase 2).

Phase 1: retrieve_top_k() — naive top-k cosine similarity.
         Kept unchanged. Called by run_eval.py and test_phase1.py for
         apples-to-apples baseline comparison. Do not modify this function.

Phase 2: retrieve_hybrid() + _retrieve_vector() — BM25 + vector union, then
         pass the combined candidate pool to the cross-encoder reranker.
         retrieve_hybrid() lives here; rerank() lives in services/reranker.py.

No pgvector index (ivfflat) is used. Rationale:
  - ivfflat is an *approximate* nearest-neighbor index — it trades accuracy
    for speed at scale.
  - At ~100-200 chunks (20-25 incidents), a full sequential scan is:
    (a) fast: ~1-5ms — negligible
    (b) exact: correct cosine similarity, no approximation error that would
        quietly skew eval numbers for reasons unrelated to RAG quality.
  - ivfflat with lists=100 on <1000 rows partitions poorly and degrades
    accuracy. Add it only if corpus grows beyond ~10k chunks, and tune
    lists = ceil(rows / 1000) at that point.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from models.db_models import Chunk
from services.embedder import embed_texts
from services.diversity import cap_per_incident


# =============================================================================
# Phase 1 — unchanged baseline
# =============================================================================

def retrieve_top_k(db: Session, query: str, k: int = 5) -> list[dict]:
    """
    Embed the query and return the k most similar postmortem chunks
    by cosine distance (ascending = most similar first).

    Phase 1 baseline — do NOT modify. Called by:
      - scripts/run_eval.py (Phase 1 scoring)
      - tests/test_phase1.py

    Returns a list of dicts:
        {"incident_id": str, "chunk_text": str, "chunk_index": int}
    Note: no "chunk_id" key — kept as-is for backward compatibility.
    """
    query_vector = embed_texts([query])[0]

    results = (
        db.query(Chunk)
        .order_by(Chunk.embedding.cosine_distance(query_vector))
        .limit(k)
        .all()
    )

    return [
        {
            "incident_id": str(c.incident_id),
            "chunk_text":  c.chunk_text,
            "chunk_index": c.chunk_index,
        }
        for c in results
    ]


# =============================================================================
# Phase 2 — hybrid retrieval
# =============================================================================

def retrieve_hybrid(
    db: Session,
    query: str,
    bm25_index: "BM25Index",  # type: ignore[name-defined]  # avoids circular import
    k: int = 20,
) -> list[dict]:
    """
    Phase 2 entry point: BM25 + vector union, deduplicated by chunk_id.

    Returns the raw candidate pool (up to 2k unique chunks) for the cross-encoder
    reranker. Does NOT apply any scoring or ranking — that is the reranker's job.

    Dedup is by chunk_id, NOT by incident_id. Two chunks from the same incident
    can independently appear (e.g. Root Cause chunk via vector similarity, Timeline
    chunk via BM25 keyword hit). Collapsing to one chunk per incident would throw
    away the reranker's ability to score each chunk on its own merits.

    Why no Reciprocal Rank Fusion (RRF):
        RRF exists to combine two incomparable ranking scores onto one scale.
        The cross-encoder reranker already produces one consistent score for every
        candidate regardless of which retriever surfaced it — RRF would be redundant
        machinery solving a problem the reranker already solves better.

    Args:
        db:         Active DB session.
        query:      User's incident description.
        bm25_index: Singleton BM25Index from app.state (built at startup,
                    rebuilt on every POST /incidents).
        k:          How many results to request from each retriever (default 20).
                    Worst-case pool size = 2k (no overlap between retrievers).

    Returns:
        List of dicts:
            {"chunk_id": str, "incident_id": str, "chunk_text": str, "chunk_index": int}
    """
    vector_hits = _retrieve_vector(db, query, k=k)
    bm25_hits   = bm25_index.search(query, k=k)

    # Union + dedup, preserving vector-first order (BM25 appended if new)
    seen: set[str] = set()
    candidates: list[dict] = []
    for hit in vector_hits + bm25_hits:
        cid = hit["chunk_id"]
        if cid not in seen:
            seen.add(cid)
            candidates.append(hit)

    return candidates


def _retrieve_vector(db: Session, query: str, k: int = 20, cap: int | None = 3) -> list[dict]:
    """
    Same cosine-distance logic as retrieve_top_k() but returns chunk_id in the
    dict (required for chunk-level dedup in retrieve_hybrid).
    
    Now over-fetches and caps at 3 chunks per incident_id to prevent single-document monopoly.
    If cap is None, returns raw top k.

    Private helper — not called directly by routers or eval scripts.
    """
    query_vector = embed_texts([query])[0]

    fetch_k = max(k * 3, 60) if cap else k
    results = (
        db.query(Chunk)
        .order_by(Chunk.embedding.cosine_distance(query_vector))
        .limit(fetch_k)
        .all()
    )

    raw_candidates = [
        {
            "chunk_id":    str(c.id),
            "incident_id": str(c.incident_id),
            "chunk_text":  c.chunk_text,
            "chunk_index": c.chunk_index,
            "chunk_summary": c.chunk_summary,
            "section_type": c.section_type,
        }
        for c in results
    ]
    
    if cap:
        from services.diversity import cap_per_incident
        return cap_per_incident(raw_candidates, cap=cap, target_k=k)
    return raw_candidates[:k]
