from db.database import SessionLocal
from services.bm25_index import BM25Index
from models.db_models import Incident
from services.agent import retrieve_node, AgentState

def test_oracle_rewrite():
    db = SessionLocal()
    bm25_index = BM25Index(db)

    # eval_022 original query
    query = "user_service is returning old account states during the billing cycle peak \u2014 recently suspended users are still getting access"
    # oracle rewrite
    rewritten_query = "read replica lag stale reads suspended users"

    state = AgentState(
        query=query,
        rewritten_query=rewritten_query,
        retry_count=1,
        candidates=[]
    )

    # We need to simulate the state coming from attempt 0, which would have candidates.
    # Let's run retrieve_node once as attempt 0 to populate state.candidates
    state0 = AgentState(query=query, rewritten_query=query, retry_count=0, candidates=[])
    state0 = retrieve_node(state0)
    
    state.candidates = state0["candidates"]

    # Now run retrieve_node as attempt 1
    new_state = retrieve_node(state)

    incidents = db.query(Incident.id, Incident.title).all()
    id_to_title = {str(i.id): i.title for i in incidents}

    print("Oracle Rewrite Test Results for eval_022:")
    for i, c in enumerate(new_state["candidates"]):
        title = id_to_title.get(c["incident_id"], "")
        print(f"  {i+1}. {title} (score: {c['reranker_score']:.3f})")

if __name__ == '__main__':
    test_oracle_rewrite()
