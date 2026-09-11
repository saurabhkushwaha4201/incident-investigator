"""
scripts/run_eval_phase2.py — Phase 2 Retrieval Accuracy Evaluation

Scoring rules: identical to run_eval.py (Phase 1 baseline) —
  - Same tier split: clear + paraphrased scored, insufficient_evidence excluded
  - Same matching: expected_source_doc title substring in retrieved incident titles
  - Same pass/fail definition: PASS = correct doc in top-5

Two modes (controls pipeline depth for layer-isolation measurement):

  python scripts/run_eval_phase2.py              # Run C: full pipeline (hybrid + reranker)
  python scripts/run_eval_phase2.py --no-rerank  # Run B: hybrid BM25+vector, no reranker

Run B isolates BM25's contribution independently of the reranker.
Run C shows the reranker's marginal contribution on top of BM25.
Run A (chunking-only) uses run_eval.py unchanged (retrieve_top_k, no BM25, no reranker).

Why three separate runs:
  All three layers (chunking, BM25, reranker) were built together but must be
  measured independently to answer "which layer fixed which failure mode."
  See implementation_plan.md sequencing section.

Additional output vs run_eval.py:
  - Per-query latency (ms) — feeds Phase 3 agentic-retry budget decision
  - Worst-case and mean latency over all scored queries

Run from project root:
    python scripts/run_eval_phase2.py
    python scripts/run_eval_phase2.py --no-rerank
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.database import SessionLocal
from models.db_models import Incident
from services.bm25_index import BM25Index
from services.retrieval import retrieve_hybrid, _retrieve_vector
from services.reranker import rerank
from services.diversity import cap_per_incident


def load_eval_set():
    with open("data/eval_set.json", "r", encoding="utf-8") as f:
        return json.load(f)


def run_retrieval_eval(db, bm25_index: BM25Index, eval_data: list, no_rerank: bool = False):
    mode_label = "Run B: Hybrid BM25+Vector (no reranker)" if no_rerank else "Run C: Hybrid BM25+Vector + Reranker"
    print("=" * 60)
    print(f"PHASE 2 EVALUATION — {mode_label}")
    if no_rerank:
        print("  Top-5 = first 5 candidates from hybrid union (position order)")
        print("  Use this to isolate BM25's contribution vs Run A (chunking-only)")
    else:
        print("  Top-5 = cross-encoder reranked top-5 from hybrid union")
        print("  Reranker marginal contribution = Run C minus Run B")
    print("=" * 60 + "\n")

    # Pre-fetch titles so we can map incident_id → title
    incidents = db.query(Incident.id, Incident.title).all()
    id_to_title = {str(i.id): i.title for i in incidents}

    scored_items   = [e for e in eval_data if e["expected_source_doc"] is not None]
    unscored_items = [e for e in eval_data if e["expected_source_doc"] is None]

    total        = len(scored_items)
    correct_top5 = 0
    correct_top1 = 0
    latencies_ms: list[float] = []
    chunk_mean_lens: list[float] = []
    chunk_max_lens: list[int] = []
    slow_query_details: list[dict] = []

    tier_stats = {
        "clear":       {"total": 0, "correct_top5": 0, "correct_top1": 0},
        "paraphrased": {"total": 0, "correct_top5": 0, "correct_top1": 0},
    }

    misses = []

    for item in scored_items:
        query          = item["query"]
        expected_title = item["expected_source_doc"]
        tier           = item["difficulty"]
        eval_id        = item["id"]

        tier_stats[tier]["total"] += 1

        t0 = time.perf_counter()
        
        if no_rerank:
            # Run B: Reciprocal Rank Fusion (RRF) to isolate BM25 vs Vector
            vector_hits = _retrieve_vector(db, query, k=20)
            bm25_hits = bm25_index.search(query, k=20)
            
            rrf_scores = {}
            for rank, hit in enumerate(vector_hits):
                cid = hit["chunk_id"]
                rrf_scores[cid] = rrf_scores.get(cid, 0) + 1.0 / (60 + rank + 1)
            for rank, hit in enumerate(bm25_hits):
                cid = hit["chunk_id"]
                rrf_scores[cid] = rrf_scores.get(cid, 0) + 1.0 / (60 + rank + 1)
                
            seen = set()
            rrf_candidates = []
            for hit in vector_hits + bm25_hits:
                cid = hit["chunk_id"]
                if cid not in seen:
                    seen.add(cid)
                    # Use 'reranker_score' key temporarily for sorting
                    hit["reranker_score"] = rrf_scores[cid]
                    rrf_candidates.append(hit)
            
            rrf_candidates.sort(key=lambda x: -x["reranker_score"])
            results = cap_per_incident(rrf_candidates, cap=2, target_k=5)
        else:
            # Run C: full pipeline — cross-encoder reranks all hybrid candidates
            candidates = retrieve_hybrid(db, query, bm25_index, k=20)
            # Track candidate text lengths before reranking
            cand_lens = [len(c["chunk_text"]) for c in candidates]
            q_mean_len = sum(cand_lens) / len(cand_lens) if cand_lens else 0
            q_max_len = max(cand_lens) if cand_lens else 0
            chunk_mean_lens.append(q_mean_len)
            chunk_max_lens.append(q_max_len)
            reranked_all = rerank(query, candidates, top_k=40)
            results = cap_per_incident(reranked_all, cap=2, target_k=5)
            
        elapsed_ms = (time.perf_counter() - t0) * 1000
        latencies_ms.append(elapsed_ms)

        retrieved_titles = [id_to_title.get(r["incident_id"], "") for r in results]

        found_in_top5 = any(expected_title in t for t in retrieved_titles)
        found_in_top1 = bool(retrieved_titles) and (expected_title in retrieved_titles[0])

        if found_in_top5:
            correct_top5 += 1
            tier_stats[tier]["correct_top5"] += 1
        else:
            misses.append({
                "id":           eval_id,
                "tier":         tier,
                "query":        query,
                "expected":     expected_title,
                "retrieved_top5": retrieved_titles,
                "latency_ms":   elapsed_ms,
            })

        if found_in_top1:
            correct_top1 += 1
            tier_stats[tier]["correct_top1"] += 1

    # ── Scored results ─────────────────────────────────────────────────────
    print(f"Scored queries (clear + paraphrased): {total}")
    print(f"  Top-5 Accuracy: {correct_top5}/{total} ({correct_top5/total*100:.1f}%)")
    print(f"  Top-1 Accuracy: {correct_top1}/{total} ({correct_top1/total*100:.1f}%)\n")

    print("Breakdown by difficulty:")
    for tier, stats in tier_stats.items():
        if stats["total"] > 0:
            top5_pct = stats["correct_top5"] / stats["total"] * 100
            top1_pct = stats["correct_top1"] / stats["total"] * 100
            print(f"  {tier.ljust(14)}: top-5 {stats['correct_top5']:2d}/{stats['total']:2d} ({top5_pct:.1f}%)  |  top-1 {stats['correct_top1']:2d}/{stats['total']:2d} ({top1_pct:.1f}%)")

    # ── Latency ────────────────────────────────────────────────────────────
    if latencies_ms:
        mean_ms = sum(latencies_ms) / len(latencies_ms)
        max_ms  = max(latencies_ms)
        latency_label = "Hybrid retrieval only (no reranker)" if no_rerank else "Hybrid retrieval + reranker"
        print(f"\nLatency ({latency_label}, excluding LLM):")
        print(f"  Mean: {mean_ms:.0f}ms  |  Max: {max_ms:.0f}ms  |  n={len(latencies_ms)}")

    if not no_rerank and chunk_mean_lens:
        overall_mean_len = sum(chunk_mean_lens) / len(chunk_mean_lens)
        overall_max_len  = max(chunk_max_lens)
        print(f"\nCandidate chunk_text lengths (chars) across all Run C queries:")
        print(f"  Mean of per-query means: {overall_mean_len:.0f} chars")
        print(f"  Max single chunk:        {overall_max_len} chars")
        print(f"  Benchmark used synthetic 200-char chunks — delta explains reranker latency gap")
        print(f"\nSlow queries (>2000ms) with their candidate pool lengths:")
        for lat, mean_l, max_l, qid in sorted(
            zip(latencies_ms, chunk_mean_lens, chunk_max_lens,
                [e["id"] for e in scored_items]),
            key=lambda x: -x[0]
        ):
            if lat > 2000:
                print(f"  [{qid}] {lat:.0f}ms — mean chunk: {mean_l:.0f} chars, max chunk: {max_l} chars")
            else:
                break

    # ── Misses ─────────────────────────────────────────────────────────────
    if misses:
        print(f"\nMISSES ({len(misses)} queries where correct doc not in top-5):")
        for m in misses:
            print(f"\n  [{m['id']}] ({m['tier']}) [{m['latency_ms']:.0f}ms]")
            print(f"    Query:    {m['query']}")
            print(f"    Expected: {m['expected']}")
            print(f"    Got top-5:")
            for i, t in enumerate(m["retrieved_top5"], 1):
                print(f"      {i}. {t}")
    else:
        print("\nNo misses — all expected docs found in top-5.")

    # ── Insufficient evidence ──────────────────────────────────────────────
    print(f"\nInsufficient-evidence queries ({len(unscored_items)}): NOT scored.")
    print("  Phase 3 confidence gate will be evaluated against these separately.")

    # ── Summary ───────────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    print(f"RESULTS — {mode_label}")
    print(f"  Top-5 Accuracy: {correct_top5}/{total} ({correct_top5/total*100:.1f}%)  [Phase 1: 96–97%]")
    print(f"  Top-1 Accuracy: {correct_top1}/{total} ({correct_top1/total*100:.1f}%)  [Phase 1: 60.0%]")
    print(f"  Targets: Top-5=100%, Top-1>85%, Paraphrased Top-1>75%")
    if no_rerank:
        print("  NOTE: Run B (BM25 isolation). Run without --no-rerank to get Run C (full pipeline).")
    else:
        print("  NOTE: Run C (full pipeline). Run with --no-rerank to isolate BM25 contribution (Run B).")
    print("=" * 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Phase 2 retrieval eval. Use --no-rerank for Run B (BM25 isolation)."
    )
    parser.add_argument(
        "--no-rerank",
        action="store_true",
        help=(
            "Run B: skip the cross-encoder reranker. Top-5 = first 5 candidates from "
            "the hybrid union in position order. Use to isolate BM25's contribution "
            "independently of the reranker."
        ),
    )
    args = parser.parse_args()

    db = SessionLocal()
    try:
        print("Building BM25 index from current corpus...")
        bm25_index = BM25Index(db)
        run_retrieval_eval(db, bm25_index, load_eval_set(), no_rerank=args.no_rerank)
    finally:
        db.close()
