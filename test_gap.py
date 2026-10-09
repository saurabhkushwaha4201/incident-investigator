import json
from db.database import SessionLocal
from services.bm25_index import BM25Index
from services.retrieval import retrieve_hybrid
from services.reranker import rerank, rerank_by_summary
from services.diversity import cap_per_incident
from models.db_models import Incident

def test_gap():
    db = SessionLocal()
    bm25_index = BM25Index(db)
    
    with open("data/eval_set.json", "r") as f:
        eval_data = json.load(f)
        
    scored = [e for e in eval_data if e["expected_source_doc"] is not None]
    
    incidents = db.query(Incident.id, Incident.title).all()
    id_to_title = {str(i.id): i.title for i in incidents}
    
    print(f"Diffing {len(scored)} queries...")
    p3_attempt0_results = {}
    for item in scored:
        query = item["query"]
        expected = item["expected_source_doc"]
        
        # Candidate generation is identical
        candidates = retrieve_hybrid(db, query, bm25_index, k=20)
        
        # Phase 2 pipeline
        p2_ranked = rerank(query, candidates, top_k=40)
        p2_results = cap_per_incident(p2_ranked, cap=2, target_k=5)
        p2_titles = [id_to_title.get(c["incident_id"], "") for c in p2_results]
        p2_top1 = bool(p2_titles) and (expected.lower() in p2_titles[0].lower())
        p2_top5 = any(expected.lower() in t.lower() for t in p2_titles)
        
        # Phase 3 attempt-0 pipeline (K=20)
        shortlist = rerank_by_summary(query, candidates, top_k=20)
        p3_ranked = rerank(query, shortlist, top_k=20)
        
        # cap per incident
        p3_capped = []
        seen = {}
        for c in p3_ranked:
            inc_id = c["incident_id"]
            if seen.get(inc_id, 0) < 2:
                p3_capped.append(c)
                seen[inc_id] = seen.get(inc_id, 0) + 1
            if len(p3_capped) == 5:
                break
        
        p3_titles = [id_to_title.get(c["incident_id"], "") for c in p3_capped]
        p3_top1 = bool(p3_titles) and (expected.lower() in p3_titles[0].lower())
        p3_top5 = any(expected.lower() in t.lower() for t in p3_titles)
        
        if p2_top1 != p3_top1 or p2_top5 != p3_top5:
            print(f"\n[{item['id']}] Differs!")
            print(f"  Expected: {expected}")
            print(f"  Phase 2: Top-1={p2_top1}, Top-5={p2_top5}")
            print(f"           {p2_titles}")
            print(f"  Phase 3: Top-1={p3_top1}, Top-5={p3_top5}")
            print(f"           {p3_titles}")
            
        p3_attempt0_results[item['id']] = p3_top1

    # False-positive retries calculation
    pass7_retries = {}
    with open("phase3_eval_results_pass7_llama3-8b.jsonl", "r") as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                pass7_retries[row["eval_id"]] = row.get("retry_count", 0) > 0
                
    false_positives = 0
    total_retries = sum(1 for q, r in pass7_retries.items() if r and q in p3_attempt0_results)
    for qid, was_correct in p3_attempt0_results.items():
        if pass7_retries.get(qid) and was_correct:
            false_positives += 1
            
    print(f"\nFalse-Positive Retries: {false_positives} out of {total_retries} total retries were already correct at Attempt 0.")
    
if __name__ == '__main__':
    test_gap()
