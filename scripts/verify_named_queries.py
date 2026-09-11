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
from services.diversity import cap_per_incident

def main():
    db = SessionLocal()
    try:
        bm25_index = BM25Index(db)
        
        incidents = db.query(Incident.id, Incident.title).all()
        id_to_title = {str(i.id): i.title for i in incidents}
        
        with open("data/eval_set.json", "r", encoding="utf-8") as f:
            eval_data = json.load(f)
            
        target_ids = {"eval_001", "eval_019", "eval_009", "eval_014", "eval_028", "eval_029"}
        targets = [e for e in eval_data if e["id"] in target_ids]
        
        print("==================================================================")
        print("VERIFYING NAMED QUERIES (Phase 2 Remediated Full Pipeline)")
        print("==================================================================\n")
        
        for item in targets:
            query = item["query"]
            expected = item["expected_source_doc"]
            eval_id = item["id"]
            
            t0 = time.perf_counter()
            candidates = retrieve_hybrid(db, query, bm25_index, k=20)
            reranked_all = rerank(query, candidates, top_k=40)
            results = cap_per_incident(reranked_all, cap=2, target_k=5)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            
            retrieved_titles = [id_to_title.get(r["incident_id"], "") for r in results]
            
            found_top1 = bool(retrieved_titles) and (expected in retrieved_titles[0])
            found_top5 = any(expected in t for t in retrieved_titles)
            
            print(f"[{eval_id}] ({item['difficulty']})")
            print(f"Query:    {query}")
            print(f"Expected: {expected}")
            
            if found_top1:
                print("Status:   [HIT] Top-1 HIT")
            elif found_top5:
                print("Status:   [WARN] Top-5 HIT, but Top-1 MISS")
            else:
                print("Status:   [MISS] Top-5 MISS")
                
            print("Retrieved:")
            for i, title in enumerate(retrieved_titles, 1):
                marker = " <--" if expected in title else ""
                print(f"  {i}. {title}{marker}")
            print()
            
    finally:
        db.close()

if __name__ == "__main__":
    main()
