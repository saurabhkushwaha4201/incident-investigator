import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["LLM_CACHE_DISABLED"] = "1"
os.environ["PYTHONUTF8"] = "1"
os.environ["HF_HUB_OFFLINE"] = "1"

from services.agent import AgentState, build_graph
import services.llm as llm

def get_git_info():
    try:
        commit_hash = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    except Exception:
        commit_hash = "unknown"
    try:
        status = subprocess.check_output(["git", "status", "--porcelain"], text=True).strip()
        dirty = bool(status)
    except Exception:
        dirty = False
    return commit_hash, dirty

def parse_args():
    parser = argparse.ArgumentParser(description="Capture out-of-corpus answers through real graph with generation")
    parser.add_argument("--eval-files", nargs="+", required=True, help="List of eval JSON files to search for query IDs")
    parser.add_argument("--ids", nargs="+", required=True, help="Query IDs to evaluate (e.g. F09 F10 F12)")
    parser.add_argument("--output-file", type=str, required=True, help="Path to output JSONL file")
    return parser.parse_args()

def run():
    args = parse_args()
    commit_hash, dirty = get_git_info()
    model = os.getenv("RUNTIME_LLM_MODEL", "openai/gpt-oss-20b")

    query_map = {}
    for ef in args.eval_files:
        if os.path.exists(ef):
            with open(ef, "r", encoding="utf-8") as f:
                for item in json.load(f):
                    query_map[item["id"]] = item.get("query", "")

    # Expand any comma-separated or space-separated ids
    target_ids = []
    for id_arg in args.ids:
        for tid in id_arg.split(","):
            tid = tid.strip()
            if tid and tid not in target_ids:
                target_ids.append(tid)

    graph = build_graph()
    rows = []

    for qid in target_ids:
        q = query_map.get(qid, "")
        if not q:
            print(f"Warning: query text for {qid} not found in provided eval files")

        tokens_before = len(llm.get_call_token_log())
        try:
            initial_state = AgentState(query=q)
            current_state = dict(initial_state.model_dump())
            nodes_executed = []

            for step in graph.stream(initial_state.model_dump()):
                node_name = list(step.keys())[0]
                nodes_executed.append(node_name)
                state_dict = step[node_name]
                if state_dict and isinstance(state_dict, dict):
                    current_state.update(state_dict)

            call_tokens = llm.get_call_token_log()[tokens_before:]
            label = current_state.get("confidence", "UNKNOWN")
            abstain_node_called = "abstain" in nodes_executed
            abstained = current_state.get("abstained", False)
            answer_text = current_state.get("answer", "")

            row = {
                "eval_id": qid,
                "query": q,
                "label": label,
                "nodes_executed": nodes_executed,
                "abstain_node_called": abstain_node_called,
                "abstained": abstained,
                "answer_text": answer_text,
                "tokens": call_tokens,
                "commit_hash": commit_hash,
                "dirty": dirty,
                "model": model,
            }
        except Exception as e:
            call_tokens = llm.get_call_token_log()[tokens_before:]
            row = {
                "eval_id": qid,
                "query": q,
                "error": repr(e),
                "error_type": type(e).__name__,
                "tokens": call_tokens,
                "commit_hash": commit_hash,
                "dirty": dirty,
                "model": model,
            }

        rows.append(row)
        print(f"Captured {qid}: label={row.get('label', 'ERROR')}, abstained={row.get('abstained', False)}")

    os.makedirs(os.path.dirname(os.path.abspath(args.output_file)), exist_ok=True)
    with open(args.output_file, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"Wrote {len(rows)} rows to {args.output_file}")

if __name__ == "__main__":
    run()

