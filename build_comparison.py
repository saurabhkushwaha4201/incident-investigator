import json

def build_comparison():
    # Load Phase 2 (Attempt 0) ranks
    with open('data/phase2_ranks.json', 'r') as f:
        attempt0_ranks = json.load(f)

    # Load Pass 7 Final results
    pass7_final = []
    with open('phase3_eval_results_pass7_llama3-8b.jsonl', 'r') as f:
        for line in f:
            if line.strip():
                pass7_final.append(json.loads(line))
                
    # We also need eval set to get the expected source doc for computing final rank
    with open('data/eval_set.json', 'r') as f:
        eval_data = json.load(f)
        eval_dict = {x['id']: x for x in eval_data}
        
    # We need DB to resolve incident IDs to titles to find ranks in Final
    from db.database import SessionLocal
    from models.db_models import Incident
    db = SessionLocal()
    id_to_title = {str(i.id): i.title for i in db.query(Incident.id, Incident.title).all()}
    db.close()
    
    comparison = []
    
    for row in pass7_final:
        eval_id = row['eval_id']
        if eval_id not in eval_dict or not eval_dict[eval_id]['expected_source_doc']:
            continue
            
        expected_title = eval_dict[eval_id]['expected_source_doc'].lower()
        
        # Calculate Final Rank
        final_rank = -1
        retrieved_ids = row.get('candidate_incident_ids', [])
        for idx, inc_id in enumerate(retrieved_ids):
            title = id_to_title.get(inc_id, "").lower()
            if expected_title in title:
                final_rank = idx + 1
                break
                
        attempt0_rank = attempt0_ranks.get(eval_id, -1)
        
        comparison.append({
            "eval_id": eval_id,
            "query": row["query"],
            "retry_count": row.get("retry_count", 0),
            "attempt0_rank": attempt0_rank if attempt0_rank > 0 else "Not in top 5",
            "final_rank": final_rank if final_rank > 0 else "Not in top 5",
            "was_unnecessary_retry": (row.get("retry_count", 0) > 0 and attempt0_rank == 1)
        })
        
    with open('data/pass7_attempt0_vs_final.json', 'w') as f:
        json.dump(comparison, f, indent=2)
        
if __name__ == '__main__':
    build_comparison()
