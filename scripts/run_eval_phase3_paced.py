import sys
import os
import json
import time
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from db.database import SessionLocal
from services.agent import build_scoring_graph, AgentState
from services.utils import norm_id
from services.rate_limiter import GroqRateLimiter

def run():
    out_file = "phase3_eval_results_paced.jsonl"
    done_eids = set()
    if os.path.exists(out_file):
        with open(out_file, "r") as f:
            for line in f:
                d = json.loads(line)
                done_eids.add(d["eval_id"])
                
    db = SessionLocal()
    with open("data/eval_set.json", "r", encoding="utf-8") as f:
        eval_set = {d["id"]: d for d in json.load(f)}
        
    limiter = GroqRateLimiter()
    scoring_graph = build_scoring_graph()
        
    for eid, d in eval_set.items():
        if eid in done_eids:
            continue
            
        print(f"Running {eid}...")
        query = d["query"]
        
        initial_state = AgentState(query=query)
        
        api_failed = False
        retry_loop_count = 0
        
        state_dict = initial_state.model_dump()
        
        # We manually step through the graph so we can catch rate limits and retry them
        # Wait, the LLM calls are INSIDE the nodes (precheck, confidence, rewrite).
        # We need the graph to just throw the Exception, then we catch it, wait, and try again from the SAME state?
        # Actually, langgraph stream doesn't easily resume from mid-node if an exception is thrown.
        # But we can just use the Pacer!
        # The pacer is already in rate_limiter. Wait, if the pacer throws 429, we just catch it and retry the WHOLE graph for that query?
        # No, "after 5 failed tries mark the query api_failed"
        
        # Stream the graph to capture state at each step
        attempt0_cands = []
        final_state = initial_state.model_dump()
        
        for try_num in range(5):
            try:
                for step in scoring_graph.stream(initial_state.model_dump()):
                    node_name = list(step.keys())[0]
                    state_dict = step[node_name]
                    
                    if node_name == "retrieve" and not attempt0_cands:
                        attempt0_cands = [
                            {
                                "incident_id": c["incident_id"],
                                "chunk_id": c["chunk_id"],
                                "score": c.get("reranker_score", 0.0)
                            }
                            for c in state_dict.get("candidates", [])
                        ]
                    final_state = state_dict
                break
            except Exception as e:
                msg = str(e)
                if "429" in msg or "Rate limit" in msg:
                    print(f"  [429] Rate limit hit. Waiting 60s (Try {try_num+1}/5)...")
                    time.sleep(60)
                else:
                    raise e
        else:
            api_failed = True
            
        # Write to JSONL
        final_cands = [
            {
                "incident_id": c["incident_id"],
                "chunk_id": c["chunk_id"],
                "score": c.get("reranker_score", 0.0)
            } 
            for c in final_state.get("candidates", [])
        ]
        
        row = {
            "eval_id": eid,
            "query": final_state.get("query", query),
            "attempt0_candidates": attempt0_cands,
            "final_candidates": final_cands,
            "retry_count": final_state.get("retry_count", 0),
            "abstained": final_state.get("abstained", False),
            "api_failed": api_failed
        }
        
        with open(out_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
            
if __name__ == "__main__":
    run()
