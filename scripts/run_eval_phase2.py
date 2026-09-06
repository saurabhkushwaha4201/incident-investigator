"""
scripts/run_eval_phase2.py — Phase 2 Retrieval Accuracy Evaluation

Scoring rules: identical to run_eval.py (Phase 1 baseline) —
  - Same tier split: clear + paraphrased scored, insufficient_evidence excluded
  - Same matching: expected_source_doc title substring in retrieved incident titles
  - Same pass/fail definition: PASS = correct doc in top-5

Pipeline under the scores: Phase 2 (hybrid BM25 + vector → cross-encoder reranking)

Why keep scoring logic identical: apples-to-apples comparison with Phase 1.
Changing the scoring method at the same time as the pipeline would conflate two
variables. Only the pipeline changes; the ruler stays the same.

Additional output vs run_eval.py:
  - Per-query latency (ms) — feeds Phase 3 agentic-retry budget decision
  - Worst-case and mean latency over all scored queries

Run from project root:
    python scripts/run_eval_phase2.py
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.database import SessionLocal
from models.db_models import Incident
from services.bm25_index import BM25Index
from services.retrieval import retrieve_hybrid
from services.reranker import rerank


def load_eval_set():
    with open("data/eval_set.json", "r", encoding="utf-8") as f:
        return json.load(f)


def run_retrieval_eval(db, bm25_index: BM25Index, eval_data: list):
    print("=======================================================")
    print("PHASE 2 EVALUATION (Hybrid BM25 + Vector + Reranker)")
    print("=======================================================\n")

    # Pre-fetch titles so we can map incident_id → title
    incidents = db.query(Incident.id, Incident.title).all()
    id_to_title = {str(i.id): i.title for i in incidents}

    scored_items   = [e for e in eval_data if e["expected_source_doc"] is not None]
    unscored_items = [e for e in eval_data if e["expected_source_doc"] is None]

    total        = len(scored_items)
    correct_top5 = 0
    correct_top1 = 0
    latencies_ms: list[float] = []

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
        candidates = retrieve_hybrid(db, query, bm25_index, k=20)
        results    = rerank(query, candidates, top_k=5)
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
        print(f"\nRetrieval + rerank latency (hybrid pipeline only, excluding LLM):")
        print(f"  Mean: {mean_ms:.0f}ms  |  Max: {max_ms:.0f}ms  |  n={len(latencies_ms)}")
        print(f"  Phase 1 POST /query baseline: ~1400–2100ms total")
        print(f"  (Reranker latency is the new addition — Phase 1 had no reranking step)")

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

    # ── Phase 2 summary ───────────────────────────────────────────────────
    print("\n" + "="*55)
    print("PHASE 2 RESULTS (compare against Phase 1 baseline)")
    print(f"  Top-5 Accuracy: {correct_top5}/{total} ({correct_top5/total*100:.1f}%)  [Phase 1: 96–97%]")
    print(f"  Top-1 Accuracy: {correct_top1}/{total} ({correct_top1/total*100:.1f}%)  [Phase 1: 60.0%]")
    print(f"  Targets: Top-5=100%, Top-1>85%, Paraphrased Top-1>75%")
    print("="*55)


if __name__ == "__main__":
    db = SessionLocal()
    try:
        print("Building BM25 index from current corpus...")
        bm25_index = BM25Index(db)
        run_retrieval_eval(db, bm25_index, load_eval_set())
    finally:
        db.close()
