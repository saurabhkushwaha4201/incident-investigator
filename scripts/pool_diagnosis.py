"""
scripts/pool_diagnosis.py — Candidate pool diagnosis for eval_set.json Top-1 misses.

Runs strictly on the 7 known eval_set.json Top-1 misses:
  eval_009, eval_014, eval_018, eval_019, eval_020, eval_022, eval_028.

For each miss, reports:
  - Vector top-20 presence (and best rank in vector_hits)
  - BM25 top-20 presence (and best rank in bm25_hits)
  - Union pool presence (and pool size)
  - Cross-encoder rank within the pool (1-indexed, or -1 if absent)
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.database import SessionLocal
from models.db_models import Incident
from services.bm25_index import BM25Index
from services.retrieval import retrieve_hybrid, _retrieve_vector
from services.reranker import rerank


TARGET_MISS_IDS = [
    "eval_004",
    "eval_023",
    "eval_025",
]


def main():
    db = SessionLocal()
    bm25_index = BM25Index(db)

    incidents = db.query(Incident.id, Incident.title).all()
    title_to_id = {i.title: str(i.id) for i in incidents}
    id_to_title = {str(i.id): i.title for i in incidents}

    with open("data/eval_set.json", "r", encoding="utf-8") as f:
        eval_data = json.load(f)

    eval_by_id = {it["id"]: it for it in eval_data}

    print("=" * 80)
    print("POOL DIAGNOSIS FOR eval_set.json TOP-1 MISSES (n=7)")
    print("=" * 80)

    for qid in TARGET_MISS_IDS:
        item = eval_by_id[qid]
        query = item["query"]
        exp_title = item["expected_source_doc"]
        exp_id = title_to_id.get(exp_title, "")

        # 1. Vector top-20
        vector_hits = _retrieve_vector(db, query, k=20)
        vec_positions = [
            idx + 1 for idx, h in enumerate(vector_hits)
            if str(h["incident_id"]).lower() == exp_id.lower()
        ]
        in_vector = len(vec_positions) > 0
        vec_best_rank = vec_positions[0] if in_vector else -1

        # 2. BM25 top-20
        bm25_hits = bm25_index.search(query, k=20)
        bm25_positions = [
            idx + 1 for idx, h in enumerate(bm25_hits)
            if str(h["incident_id"]).lower() == exp_id.lower()
        ]
        in_bm25 = len(bm25_positions) > 0
        bm25_best_rank = bm25_positions[0] if in_bm25 else -1

        # 3. Hybrid union pool
        candidates = retrieve_hybrid(db, query, bm25_index, k=20)
        in_pool = any(str(c["incident_id"]).lower() == exp_id.lower() for c in candidates)
        pool_size = len(candidates)

        # 4. Cross-encoder rank within pool
        ce_rank_in_pool = -1
        ce_score = None
        if in_pool:
            reranked_pool = rerank(query, candidates, top_k=len(candidates))
            for pos, cand in enumerate(reranked_pool):
                if str(cand["incident_id"]).lower() == exp_id.lower():
                    ce_rank_in_pool = pos + 1
                    ce_score = cand.get("reranker_score")
                    break

        score_str = f"{ce_score:.4f}" if ce_score is not None else "N/A"
        print(f"\nQuery ID: {qid}")
        print(f"  Query: \"{query}\"")
        print(f"  Expected: \"{exp_title}\" ({exp_id})")
        print(f"  Vector top-20:       {in_vector} (best rank: {vec_best_rank if in_vector else 'absent'})")
        print(f"  BM25 top-20:         {in_bm25} (best rank: {bm25_best_rank if in_bm25 else 'absent'})")
        print(f"  In Union Pool:       {in_pool} (pool size: {pool_size})")
        print(f"  CE Rank in Pool:     {ce_rank_in_pool} (score: {score_str})")

    db.close()


if __name__ == "__main__":
    main()
