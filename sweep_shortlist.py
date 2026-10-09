import json
import time
from db.database import SessionLocal
from services.bm25_index import BM25Index
from services.retrieval import retrieve_hybrid
from services.reranker import rerank, rerank_by_summary
from services.diversity import cap_per_incident

def sweep_shortlist():
    db = SessionLocal()
    bm25_index = BM25Index(db)
    
    with open("data/eval_set.json", "r") as f:
        eval_data = json.load(f)
        
    # Filter out insufficient evidence
    queries = [q for q in eval_data if q["difficulty"] != "insufficient_evidence"]
    
    from models.db_models import Incident
    incidents = db.query(Incident.id, Incident.title).all()
    id_to_title = {str(i.id): i.title for i in incidents}
    
    k_values = [10, 15, 20, 25, 40]
    
    print("Pre-loading models...")
    # warm up models
    rerank_by_summary("test", [{"chunk_id": "1", "chunk_summary": "test", "chunk_text": "test"}], top_k=1)
    rerank("test", [{"chunk_id": "1", "chunk_text": "test"}], top_k=1)
    
    print("Running Shortlist Sweep...")
    for K in k_values:
        start_time = time.time()
        top1 = 0
        top5 = 0
        
        for item in queries:
            qid = item["id"]
            query = item["query"]
            expected = item["expected_source_doc"]
            
            candidates = retrieve_hybrid(db, query, bm25_index, k=20)
            
            if K < len(candidates):
                shortlist = rerank_by_summary(query, candidates, top_k=K)
            else:
                shortlist = candidates
                
            ranked = rerank(query, shortlist, top_k=K)
            
            capped = cap_per_incident(ranked, cap=2, target_k=5)
            
            # evaluate
            titles = [id_to_title.get(c["incident_id"], "") for c in capped]
            
            if titles and expected.lower() in titles[0].lower():
                top1 += 1
                top5 += 1
            elif any(expected.lower() in t.lower() for t in titles):
                top5 += 1
                
        end_time = time.time()
        avg_ms = ((end_time - start_time) / len(queries)) * 1000
        print(f"K={K:2d} | Top-1: {top1:2d}/30 ({top1/30*100:.1f}%) | Top-5: {top5:2d}/30 ({top5/30*100:.1f}%) | Latency: {avg_ms:.1f} ms")

if __name__ == '__main__':
    sweep_shortlist()
