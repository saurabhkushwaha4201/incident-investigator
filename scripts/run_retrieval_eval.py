"""
scripts/run_retrieval_eval.py — Standardized Phase 2 retrieval evaluation script.

Evaluates production retrieval pipeline (Hybrid BM25+Vector -> Cross-Encoder -> cap=2 -> Top-5)
across four sets:
  1. eval_set.json (30 answerable queries)
  2. eval_set_fresh_v2.json (8 answerable queries)
  3. eval_set_blind_v3.json (5 answerable queries)
  4. eval_set_blind_v4.json (37 answerable queries)

Outputs results to stdout and records per-query rows to results/phase2_baseline.jsonl.
"""
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.database import SessionLocal
from models.db_models import Incident
from services.bm25_index import BM25Index
from services.retrieval import retrieve_hybrid
from services.reranker import rerank
from services.diversity import cap_per_incident


def main():
    db = SessionLocal()
    bm25_index = BM25Index(db)

    incidents = db.query(Incident.id, Incident.title).all()
    title_to_id = {i.title: str(i.id) for i in incidents}
    id_to_title = {str(i.id): i.title for i in incidents}

    eval_files = [
        ("eval_set", "data/eval_set.json"),
        ("fresh_v2", "data/eval_set_fresh_v2.json"),
        ("blind_v3", "data/eval_set_blind_v3.json"),
        ("blind_v4", "data/eval_set_blind_v4.json"),
    ]

    os.makedirs("results", exist_ok=True)
    jsonl_records = []

    enable_candidate_a = os.getenv("ENABLE_CANDIDATE_A", "0") in ("1", "true", "True")
    mode_label = "CANDIDATE A EVALUATION (incident title on cross-encoder input)" if enable_candidate_a else "PHASE 2 RETRIEVAL BASELINE EVALUATION"
    jsonl_filename = "phase2_candidate_a.jsonl" if enable_candidate_a else "phase2_baseline.jsonl"

    print("=" * 80)
    print(mode_label)
    print("=" * 80)

    for set_name, file_path in eval_files:
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        # Scored items only (expected_source_doc is not None)
        scored_items = [it for it in data if it.get("expected_source_doc") is not None]
        total_queries = len(scored_items)

        print(f"\n--- SET: {set_name} ({file_path}) ---")
        print(f"Total scored queries: {total_queries}")
        print("Per-query results (id, expected_incident_id, rank in final Top-5):")

        top1_count = 0
        top5_count = 0

        # For blind_v4 specific slices
        v4_subset_33_top1 = 0
        v4_subset_33_top5 = 0
        v4_tier_counts = defaultdict(lambda: {"total": 0, "top1": 0, "top5": 0})
        v4_incident_queries = defaultdict(list)

        v4_overlap_ids = {"V4-12", "V4-23", "V4-28", "V4-37"}

        for item in scored_items:
            qid = item["id"]
            query = item["query"]
            exp_title = item["expected_source_doc"]
            exp_id = item.get("expected_incident_id") or title_to_id.get(exp_title, "")
            tier = item.get("difficulty", "unspecified")

            # Production retrieval pipeline
            candidates = retrieve_hybrid(db, query, bm25_index, k=20)
            reranked = rerank(query, candidates, top_k=40)
            final_top5 = cap_per_incident(reranked, cap=2, target_k=5)

            # Determine rank of expected incident in final top-5 (1-indexed, or -1 if absent)
            rank = -1
            for pos, cand in enumerate(final_top5):
                cand_id = str(cand["incident_id"]).lower()
                if cand_id == exp_id.lower() or (exp_title and exp_title in id_to_title.get(cand_id, "")):
                    rank = pos + 1
                    break

            is_top1 = (rank == 1)
            is_top5 = (1 <= rank <= 5)

            if is_top1:
                top1_count += 1
            if is_top5:
                top5_count += 1

            print(f"  {qid.ljust(10)} | exp_id: {exp_id} | rank: {rank:2d}")

            # Record for JSONL
            record = {
                "set": set_name,
                "id": qid,
                "query": query,
                "expected_incident_id": exp_id,
                "expected_source_doc": exp_title,
                "difficulty": tier,
                "rank": rank,
                "top1": is_top1,
                "top5": is_top5,
                "retrieved_top5": [
                    {
                        "rank": idx + 1,
                        "incident_id": str(c["incident_id"]),
                        "title": id_to_title.get(str(c["incident_id"]), ""),
                    }
                    for idx, c in enumerate(final_top5)
                ],
            }
            jsonl_records.append(record)

            # v4-specific accounting
            if set_name == "blind_v4":
                if qid not in v4_overlap_ids:
                    if is_top1:
                        v4_subset_33_top1 += 1
                    if is_top5:
                        v4_subset_33_top5 += 1

                v4_tier_counts[tier]["total"] += 1
                if is_top1:
                    v4_tier_counts[tier]["top1"] += 1
                if is_top5:
                    v4_tier_counts[tier]["top5"] += 1

                v4_incident_queries[exp_id].append({"id": qid, "rank": rank, "top1": is_top1, "top5": is_top5})

        # Summary for the set
        print(f"\n{set_name} Summary:")
        print(f"  Top-1: {top1_count}/{total_queries}")
        print(f"  Top-5: {top5_count}/{total_queries}")

        # Extra slices for v4
        if set_name == "blind_v4":
            print(f"\nblind_v4 Detail Breakdown:")
            print(f"  All 37 queries:       Top-1: {top1_count}/37 | Top-5: {top5_count}/37")
            print(f"  Subset 33 (no overlap): Top-1: {v4_subset_33_top1}/33 | Top-5: {v4_subset_33_top5}/33")

            print(f"\n  By Difficulty Tier:")
            for t in ["clear", "paraphrased"]:
                tc = v4_tier_counts[t]
                print(f"    {t.ljust(12)}: Top-1: {tc['top1']}/{tc['total']} | Top-5: {tc['top5']}/{tc['total']}")

            # Per incident metric: all queries for the incident must hit
            inc_top1_hits = 0
            inc_top5_hits = 0
            total_incidents = len(v4_incident_queries)

            for inc_id, q_results in v4_incident_queries.items():
                if all(q["top1"] for q in q_results):
                    inc_top1_hits += 1
                if all(q["top5"] for q in q_results):
                    inc_top5_hits += 1

            print(f"\n  Per-Incident Success (all queries for incident must hit):")
            print(f"    Top-1: {inc_top1_hits}/{total_incidents}")
            print(f"    Top-5: {inc_top5_hits}/{total_incidents}")

    # Write results to jsonl
    jsonl_path = os.path.join("results", jsonl_filename)
    with open(jsonl_path, "w", encoding="utf-8") as f:
        for rec in jsonl_records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"\nWrote {len(jsonl_records)} rows to {jsonl_path}")

    db.close()


if __name__ == "__main__":
    main()
