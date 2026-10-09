"""
scripts/benchmark_reranker_summary.py -- Phase 3 Step 2 latency measurement.

Measures rerank_by_summary() against the REAL eval corpus (not synthetic chunks).
This is the gate check before building any agentic logic that depends on the
~600-900ms projection. If the number does not land there, the retry cap (MAX_RETRIES)
and the latency budget in phase3_plan.md Section 5 need to be revisited.

Methodology mirrors benchmark_reranker.py (Phase 2) for apples-to-apples comparison:
  - Uses the real eval_set.json queries (not synthetic)
  - Runs retrieve_hybrid() first to get the real candidate pool (~40 chunks)
  - Joins chunk_summary from DB for each candidate
  - Times only the rerank_by_summary() call (excludes retrieval, DB query)
  - Runs a warmup pass before timing to exclude model cold-start

Output:
  - Mean / median / p95 / max latency over all scored queries
  - Comparison row vs Phase 2 baseline (~2126ms mean with full chunk_text)
  - Per-query latency so outliers are visible
  - Pass/fail verdict against ~600-900ms target

Run from the project root:
    python scripts/benchmark_reranker_summary.py
"""
import json
import os
import sys
import time
import statistics

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.database import SessionLocal
from models.db_models import Chunk
from services.bm25_index import BM25Index
from services.retrieval import retrieve_hybrid
from services.reranker import rerank_by_summary

PHASE2_MEAN_MS = 2126   # baseline from run_eval_phase2.py Run C
TARGET_MAX_MS  = 900    # upper bound of the ~600-900ms projection


def load_eval_queries() -> list[str]:
    with open("data/eval_set.json", "r", encoding="utf-8") as f:
        data = json.load(f)
    # Score only queries with an expected answer (same filter as eval scripts)
    return [e["query"] for e in data if e.get("expected_source_doc")]


def enrich_with_summaries(candidates: list[dict], db) -> list[dict]:
    """
    Add chunk_summary to each candidate dict by joining from the DB.
    retrieve_hybrid() returns chunk_id -- use it to fetch chunk_summary.
    """
    chunk_ids = [c["chunk_id"] for c in candidates]
    rows = (
        db.query(Chunk.id, Chunk.chunk_summary)
        .filter(Chunk.id.in_(chunk_ids))
        .all()
    )
    summary_map = {str(r.id): r.chunk_summary for r in rows}
    return [
        {**c, "chunk_summary": summary_map.get(c["chunk_id"])}
        for c in candidates
    ]


def run_benchmark():
    db = SessionLocal()
    try:
        print("Building BM25 index...")
        bm25_index = BM25Index(db)

        queries = load_eval_queries()
        print(f"Loaded {len(queries)} scored queries from eval_set.json\n")

        # Warmup pass (excluded from timing) -- warms up the cross-encoder
        print("Warming up cross-encoder (first call excluded from timing)...")
        warmup_candidates = retrieve_hybrid(db, queries[0], bm25_index)
        warmup_candidates = enrich_with_summaries(warmup_candidates, db)
        rerank_by_summary(queries[0], warmup_candidates)
        print("Warmup done.\n")

        print("=" * 60)
        print("LATENCY -- rerank_by_summary() on real eval corpus")
        print("=" * 60)

        latencies_ms: list[float] = []
        pool_sizes: list[int] = []

        for i, query in enumerate(queries):
            candidates = retrieve_hybrid(db, query, bm25_index)
            candidates = enrich_with_summaries(candidates, db)
            pool_sizes.append(len(candidates))

            t0 = time.perf_counter()
            rerank_by_summary(query, candidates)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            latencies_ms.append(elapsed_ms)

            print(f"  [{i+1:02d}] {elapsed_ms:6.0f}ms  pool={len(candidates)}")

        print("\n" + "=" * 60)
        print("RESULTS")
        print("=" * 60)
        print(f"  Queries measured  : {len(latencies_ms)}")
        print(f"  Pool size mean    : {statistics.mean(pool_sizes):.1f}")
        print()
        mean_ms   = statistics.mean(latencies_ms)
        median_ms = statistics.median(latencies_ms)
        sorted_lat = sorted(latencies_ms)
        p95_idx   = max(0, int(len(sorted_lat) * 0.95) - 1)
        p95_ms    = sorted_lat[p95_idx]
        max_ms    = max(latencies_ms)
        print(f"  Mean latency      : {mean_ms:.0f}ms")
        print(f"  Median latency    : {median_ms:.0f}ms")
        print(f"  p95 latency       : {p95_ms:.0f}ms")
        print(f"  Max latency       : {max_ms:.0f}ms")
        print()
        print(f"  Phase 2 baseline  : {PHASE2_MEAN_MS}ms  (full chunk_text)")
        speedup = PHASE2_MEAN_MS / mean_ms if mean_ms > 0 else float("inf")
        print(f"  Speedup vs P2     : {speedup:.1f}x")
        print()

        if mean_ms <= TARGET_MAX_MS:
            print(f"  Projection CHECK  : {mean_ms:.0f}ms <= {TARGET_MAX_MS}ms -- PASSED")
            print("  Safe to proceed to Step 3 (query rewrite node).")
        else:
            print(f"  Projection CHECK  : {mean_ms:.0f}ms > {TARGET_MAX_MS}ms -- FAILED")
            print("  Revisit MAX_RETRIES before building the agentic retry loop.")
        print("=" * 60)

    finally:
        db.close()


if __name__ == "__main__":
    run_benchmark()
