import json
from db.database import SessionLocal
from services.bm25_index import BM25Index
from services.retrieval import retrieve_hybrid
from services.reranker import rerank, rerank_by_summary
from services.diversity import cap_per_incident
from services.llm import rewrite_query

def test_query(qid, query, expected_title, is_retry=False):
    db = SessionLocal()
    bm25_index = BM25Index(db)
    
    # Simulate attempt 0
    c0 = retrieve_hybrid(db, query, bm25_index)
    
    if is_retry:
        if qid == 'eval_030':
            rw = 'revenue figures lower upstream event counts billing period'
        else:
            rw = 'user_service returning old account states billing cycle peak recently suspended users getting access'
        print(f"Rewritten: {rw}")
        c1 = retrieve_hybrid(db, rw, bm25_index)
        pool = {c["chunk_id"]: c for c in c0 + c1}
        rw_query = rw
    else:
        pool = {c["chunk_id"]: c for c in c0}
        rw_query = query
        
    all_candidates = list(pool.values())
    
    # Stage 1: max of summary scores
    # Since summary scores are cosine similarities, they are perfectly comparable!
    s0 = rerank_by_summary(query, all_candidates, top_k=len(all_candidates))
    s1 = rerank_by_summary(rw_query, all_candidates, top_k=len(all_candidates))
    
    s0_map = {c['chunk_id']: c['reranker_score'] for c in s0}
    s1_map = {c['chunk_id']: c['reranker_score'] for c in s1}
    
    for c in all_candidates:
        c['reranker_score'] = max(s0_map.get(c['chunk_id'], -999), s1_map.get(c['chunk_id'], -999))
        
    all_candidates.sort(key=lambda x: x['reranker_score'], reverse=True)
    shortlist = all_candidates[:15]
    
    # Stage 2: max of full-text scores
    r0 = rerank(query, shortlist, top_k=15)
    r1 = rerank(rw_query, shortlist, top_k=15)
    
    r0_map = {c['chunk_id']: c['reranker_score'] for c in r0}
    r1_map = {c['chunk_id']: c['reranker_score'] for c in r1}
    
    for c in shortlist:
        c['reranker_score'] = max(r0_map.get(c['chunk_id'], -999), r1_map.get(c['chunk_id'], -999))
        
    shortlist.sort(key=lambda x: x['reranker_score'], reverse=True)
    
    capped = cap_per_incident(shortlist, cap=2, target_k=5)
    
    from models.db_models import Incident
    incidents = db.query(Incident.id, Incident.title).all()
    id_to_title = {str(i.id): i.title for i in incidents}
    
    print(f"Results for {qid}:")
    for i, c in enumerate(capped):
        title = id_to_title.get(c["incident_id"], "")
        match = "TRUE" if expected_title.lower() in title.lower() else "FALSE"
        print(f"  {i+1}. {title[:50]}... [{match}] (score: {c['reranker_score']:.3f})")
    print()

if __name__ == '__main__':
    # eval_030 is a false retry (should stay rank 1)
    test_query('eval_030', 
               'We noticed our revenue figures were 3% lower than upstream event counts for this billing period', 
               'Idempotent upsert race billing undercount', 
               is_retry=True)
               
    # eval_022 is a true retry (needs rewrite to hit top 5)
    test_query('eval_022', 
               'user_service is returning old account states during the billing cycle peak \u2014 recently suspended users are still getting access', 
               'Stale read from read replica due to replication lag', 
               is_retry=True)
