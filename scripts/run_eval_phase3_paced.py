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
    out_file = os.getenv("EVAL_OUTPUT_FILE", "phase3_eval_results_paced.jsonl")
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
        
    from services.agent import get_max_retries
    from services.llm import get_call_token_log, clear_call_token_log, _ROLE_CONFIG, Role

    filter_ids_env = os.getenv("EVAL_IDS")
    if filter_ids_env:
        target_eids = set(x.strip() for x in filter_ids_env.split(",") if x.strip())
        eval_set = {k: v for k, v in eval_set.items() if k in target_eids}

    for eid, d in eval_set.items():
        if eid in done_eids:
            continue

        print(f"Running {eid}...")
        query = d["query"]

        clear_call_token_log()
        initial_state = AgentState(query=query)

        api_failed = False
        attempt0_cands = []
        final_state = dict(initial_state.model_dump())

        for try_num in range(5):
            try:
                current_state = dict(initial_state.model_dump())
                for step in scoring_graph.stream(initial_state.model_dump()):
                    node_name = list(step.keys())[0]
                    state_dict = step[node_name]
                    if state_dict and isinstance(state_dict, dict):
                        current_state.update(state_dict)
                        if node_name == "retrieve" and not attempt0_cands:
                            attempt0_cands = [
                                {
                                    "incident_id": c["incident_id"],
                                    "chunk_id": c["chunk_id"],
                                    "score": c.get("reranker_score", c.get("score", 0.0))
                                }
                                for c in state_dict.get("candidates", [])
                            ]
                final_state = current_state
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

        retry_count = final_state.get("retry_count", 0)
        max_retries = get_max_retries()
        assert retry_count <= max_retries, f"Query {eid} retry_count {retry_count} exceeds MAX_RETRIES {max_retries}"

        call_tokens = get_call_token_log()
        prompt_tokens = sum(c["prompt_tokens"] for c in call_tokens)
        completion_tokens = sum(c["completion_tokens"] for c in call_tokens)
        token_usage = {
            "calls": call_tokens,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens
        }

        final_cands_on = [
            {
                "incident_id": c["incident_id"],
                "chunk_id": c["chunk_id"],
                "score": c.get("reranker_score", c.get("score", 0.0))
            } 
            for c in final_state.get("candidates_guard_on", final_state.get("candidates", []))
        ]
        final_cands_off = [
            {
                "incident_id": c["incident_id"],
                "chunk_id": c["chunk_id"],
                "score": c.get("reranker_score", c.get("score", 0.0))
            } 
            for c in final_state.get("candidates_guard_off", final_state.get("candidates", []))
        ]

        commit_hash = os.popen("git rev-parse HEAD").read().strip()
        real_model = _ROLE_CONFIG[Role.RUNTIME]["model"]

        row = {
            "eval_id": eid,
            "query": final_state.get("query", query),
            "attempt0_candidates": attempt0_cands,
            "final_candidates": final_cands_on,
            "final_candidates_guard_on": final_cands_on,
            "final_candidates_guard_off": final_cands_off,
            "retry_count": retry_count,
            "abstained": final_state.get("abstained", False),
            "api_failed": api_failed,
            "token_usage": token_usage,
            "model": real_model,
            "commit_hash": commit_hash
        }

        with open(out_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
            
if __name__ == "__main__":
    run()
