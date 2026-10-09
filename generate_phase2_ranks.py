import json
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
    id_to_title = {str(i.id): i.title for i in incidents}
    
    with open('data/eval_set.json', 'r') as f:
        eval_data = json.load(f)
        
    phase2_ranks = {}
    
    for item in eval_data:
        if item['expected_source_doc'] is None:
            continue
            
        query = item['query']
        expected_title = item['expected_source_doc']
        
        candidates = retrieve_hybrid(db, query, bm25_index, k=20)
        reranked_all = rerank(query, candidates, top_k=40)
        results = cap_per_incident(reranked_all, cap=2, target_k=5)
        
        retrieved_titles = [id_to_title.get(r["incident_id"], "") for r in results]
        
        rank = -1
        for i, title in enumerate(retrieved_titles):
            if expected_title.lower() in title.lower():
                rank = i + 1
                break
                
        phase2_ranks[item['id']] = rank
        
    with open('data/phase2_ranks.json', 'w') as f:
        json.dump(phase2_ranks, f, indent=2)
        
    db.close()

if __name__ == '__main__':
    main()
