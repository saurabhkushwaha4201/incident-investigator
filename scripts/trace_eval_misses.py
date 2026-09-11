import json
from db.database import SessionLocal
from services.bm25_index import BM25Index
from services.retrieval import _retrieve_vector
from services.diversity import cap_per_incident
from services.reranker import rerank

from models.db_models import Incident

db = SessionLocal()
bm25_index = BM25Index(db)

incidents = db.query(Incident.id, Incident.title).all()
id_to_title = {str(i.id): i.title for i in incidents}

QUERIES_TO_TRACE = ["eval_014", "eval_028"]

with open("data/eval_set.json", "r", encoding="utf-8") as f:
    eval_data = json.load(f)

for eval_id in QUERIES_TO_TRACE:
    print(f"\n{'='*50}\nTRACING {eval_id}\n{'='*50}")
    item = next(e for e in eval_data if e["id"] == eval_id)
    query = item["query"]
    expected = item["expected_source_doc"]
    
    expected_in_title = lambda r: expected in id_to_title.get(r["incident_id"], "")
    
    # 1. Uncapped Vector (k=60)
    print("\n--- 1. Raw Vector (k=60, Uncapped) ---")
    raw_vector = _retrieve_vector(db, query, k=60, cap=None)
    vector_ranks = [i for i, r in enumerate(raw_vector) if expected_in_title(r)]
    if not vector_ranks:
        print(f"[MISS] Expected incident not found in top 60 raw vector results.")
    else:
        for rank in vector_ranks:
            print(f"[HIT] Found at rank {rank+1}")
            
    # 2. Capped Vector (k=60, cap=3)
    print("\n--- 2. Capped Vector (cap=3 applied) ---")
    capped_vector = cap_per_incident(raw_vector, cap=3, target_k=60)
    capped_vector_ranks = [i for i, r in enumerate(capped_vector) if expected_in_title(r)]
    if not capped_vector_ranks:
        print(f"[MISS] Expected incident not found after cap=3.")
    else:
        for rank in capped_vector_ranks:
            print(f"[HIT] Found at rank {rank+1}")
            
    # 3. Raw BM25 (k=60, uncapped)
    print("\n--- 3. Raw BM25 (k=60, Uncapped) ---")
    raw_bm25 = bm25_index.search(query, k=60, cap=None)
    bm25_ranks = [i for i, r in enumerate(raw_bm25) if expected_in_title(r)]
    if not bm25_ranks:
        print(f"[MISS] Expected incident not found in top 60 raw BM25 results.")
    else:
        for rank in bm25_ranks:
            print(f"[HIT] Found at rank {rank+1}")
            
    # 4. RRF Merge (over capped candidates)
    capped_bm25 = cap_per_incident(raw_bm25, cap=3, target_k=60)
    
    rrf_scores = {}
    for rank, hit in enumerate(capped_vector):
        cid = hit["chunk_id"]
        rrf_scores[cid] = rrf_scores.get(cid, 0) + 1.0 / (60 + rank + 1)
    for rank, hit in enumerate(capped_bm25):
        cid = hit["chunk_id"]
        rrf_scores[cid] = rrf_scores.get(cid, 0) + 1.0 / (60 + rank + 1)
        
    seen = set()
    rrf_candidates = []
    for hit in capped_vector + capped_bm25:
        cid = hit["chunk_id"]
        if cid not in seen:
            seen.add(cid)
            hit["reranker_score"] = rrf_scores[cid]
            rrf_candidates.append(hit)
            
    rrf_candidates.sort(key=lambda x: -x["reranker_score"])
    
    print("\n--- 4. RRF Merge (Top 20) ---")
    rrf_top20 = rrf_candidates[:20]
    rrf_ranks = [i for i, r in enumerate(rrf_top20) if expected_in_title(r)]
    if not rrf_ranks:
        print(f"[MISS] Expected incident not found in top 20 RRF candidates.")
    else:
        for rank in rrf_ranks:
            print(f"[HIT] Found at rank {rank+1}")
            
    # 5. Reranker (over RRF top 20)
    print("\n--- 5. Reranker (Top 20 reranked) ---")
    reranked = rerank(query, rrf_top20, top_k=20)
    reranked_ranks = [i for i, r in enumerate(reranked) if expected_in_title(r)]
    if not reranked_ranks:
        print(f"[MISS] Expected incident not found after reranking.")
    else:
        for rank in reranked_ranks:
            print(f"[HIT] Found at rank {rank+1}")
            
    # 6. Final Cap=2
    print("\n--- 6. Final Output (cap=2 over reranked) ---")
    final_output = cap_per_incident(reranked, cap=2, target_k=5)
    final_ranks = [i for i, r in enumerate(final_output) if expected_in_title(r)]
    if not final_ranks:
        print(f"[MISS] Expected incident not found in final top 5.")
    else:
        for rank in final_ranks:
            print(f"[HIT] Found at rank {rank+1}")
