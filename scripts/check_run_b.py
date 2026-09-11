import json, time
from db.database import SessionLocal
from models.db_models import Incident
from services.bm25_index import BM25Index
from services.retrieval import _retrieve_vector

db = SessionLocal()
bm25_index = BM25Index(db)
incidents = db.query(Incident.id, Incident.title).all()
id_to_title = {str(i.id): i.title for i in incidents}

with open("data/eval_set.json", "r", encoding="utf-8") as f:
    eval_data = json.load(f)

scored = [e for e in eval_data if e["expected_source_doc"]]
correct_rrf_no_cap = 0
correct_rrf_with_cap = 0
correct_vector_no_cap = 0

for item in scored:
    query = item["query"]
    expected = item["expected_source_doc"]
    
    # Branch 1: Truly uncapped RRF
    vector_hits_uncapped = _retrieve_vector(db, query, k=20, cap=None)
    bm25_hits_uncapped = bm25_index.search(query, k=20, cap=None)
    
    # Also check pure vector without cap (Should match Run A: 86.7%)
    if any(expected in id_to_title.get(r["incident_id"], "") for r in vector_hits_uncapped[:5]):
        correct_vector_no_cap += 1
    
    rrf_scores = {}
    for rank, hit in enumerate(vector_hits_uncapped):
        cid = hit["chunk_id"]
        rrf_scores[cid] = rrf_scores.get(cid, 0) + 1.0 / (60 + rank + 1)
    for rank, hit in enumerate(bm25_hits_uncapped):
        cid = hit["chunk_id"]
        rrf_scores[cid] = rrf_scores.get(cid, 0) + 1.0 / (60 + rank + 1)
        
    seen = set()
    rrf_candidates_uncapped = []
    for hit in vector_hits_uncapped + bm25_hits_uncapped:
        cid = hit["chunk_id"]
        if cid not in seen:
            seen.add(cid)
            hit["reranker_score"] = rrf_scores[cid]
            rrf_candidates_uncapped.append(hit)
            
    rrf_candidates_uncapped.sort(key=lambda x: -x["reranker_score"])
    
    res_uncapped = rrf_candidates_uncapped[:5]
    if any(expected in id_to_title.get(r["incident_id"], "") for r in res_uncapped):
        correct_rrf_no_cap += 1
        
    # Branch 2: Capped RRF (Run B behavior)
    vector_hits_capped = _retrieve_vector(db, query, k=20, cap=3)
    bm25_hits_capped = bm25_index.search(query, k=20, cap=3)
    
    rrf_scores_capped = {}
    for rank, hit in enumerate(vector_hits_capped):
        cid = hit["chunk_id"]
        rrf_scores_capped[cid] = rrf_scores_capped.get(cid, 0) + 1.0 / (60 + rank + 1)
    for rank, hit in enumerate(bm25_hits_capped):
        cid = hit["chunk_id"]
        rrf_scores_capped[cid] = rrf_scores_capped.get(cid, 0) + 1.0 / (60 + rank + 1)
        
    seen_capped = set()
    rrf_candidates_capped = []
    for hit in vector_hits_capped + bm25_hits_capped:
        cid = hit["chunk_id"]
        if cid not in seen_capped:
            seen_capped.add(cid)
            hit["reranker_score"] = rrf_scores_capped[cid]
            rrf_candidates_capped.append(hit)
            
    rrf_candidates_capped.sort(key=lambda x: -x["reranker_score"])
    
    res_capped = rrf_candidates_capped[:5]
    if any(expected in id_to_title.get(r["incident_id"], "") for r in res_capped):
        correct_rrf_with_cap += 1

print(f"Top-5 Pure Vector (No Cap): {correct_vector_no_cap}/30")
print(f"Top-5 RRF (No Cap): {correct_rrf_no_cap}/30")
print(f"Top-5 RRF (With Cap=3 upstream): {correct_rrf_with_cap}/30")
