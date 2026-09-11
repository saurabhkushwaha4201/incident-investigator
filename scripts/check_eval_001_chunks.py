import json
from db.database import SessionLocal
from services.bm25_index import BM25Index
from services.retrieval import _retrieve_vector
from services.diversity import cap_per_incident
from services.reranker import rerank

db = SessionLocal()
bm25_index = BM25Index(db)

with open("data/eval_set.json", "r", encoding="utf-8") as f:
    eval_data = json.load(f)

item = next(e for e in eval_data if e["id"] == "eval_001")
query = item["query"]

raw_vector = _retrieve_vector(db, query, k=60, cap=None)
capped_vector = cap_per_incident(raw_vector, cap=3, target_k=60)

raw_bm25 = bm25_index.search(query, k=60, cap=None)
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
rrf_top20 = rrf_candidates[:20]

reranked = rerank(query, rrf_top20, top_k=20)
final_output = cap_per_incident(reranked, cap=2, target_k=5)

print(f"EVAL 001 QUERY: {query}")
print("\n--- FINAL OUTPUT (TOP 5) ---")
for i, r in enumerate(final_output):
    print(f"\nRank {i+1}: Incident {r['incident_id']} (Score: {r['reranker_score']:.4f})")
    print(f"Text snippet: {r['chunk_text'][:200]}...")
