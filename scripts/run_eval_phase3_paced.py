import sys
import os
import json
import time
import argparse
import subprocess
import traceback

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from services.agent import build_scoring_graph, AgentState, get_max_retries, _get_candidate_score
from services.llm import get_call_token_log, clear_call_token_log, _ROLE_CONFIG, Role

def parse_args():
    parser = argparse.ArgumentParser(description="Run Phase 3 Paced Evaluation")
    parser.add_argument("--eval-file", type=str, default=None, help="Path to eval set JSON")
    parser.add_argument("--fresh", action="store_true", default=os.getenv("EVAL_FRESH", "0") == "1", help="Use fresh v2 eval set")
    parser.add_argument("--slice2", action="store_true", default=os.getenv("EVAL_SLICE2", "0") == "1", help="Use slice 2 fresh set")
    parser.add_argument("--run-name", type=str, default="phase3_eval", help="Prefix for output file")
    parser.add_argument("--mode", type=str, default=None, choices=["guard", "retries-off", "cached", "live"], help="Evaluation mode")
    parser.add_argument("--eval-ids", type=str, default=None, help="Comma-separated eval_ids to run")
    parser.add_argument("--output-file", type=str, default=None, help="Explicit output filename override")
    parser.add_argument("--max-retries", type=int, default=None, help="Override MAX_RETRIES")
    return parser.parse_args()

import hashlib

def get_source_hashes(eval_file: str) -> dict:
    file_map = {
        "hash_agent_py": "services/agent.py",
        "hash_retrieval_py": "services/retrieval.py",
        "hash_reranker_py": "services/reranker.py",
        "hash_llm_py": "services/llm.py",
        "hash_diversity_py": "services/diversity.py",
        "hash_eval_file": eval_file,
    }
    hashes = {}
    for key, path in file_map.items():
        if os.path.exists(path):
            with open(path, "rb") as f:
                hashes[key] = hashlib.sha256(f.read()).hexdigest()
        else:
            hashes[key] = None
    hashes["eval_file"] = eval_file
    hashes["reranker_sha256"] = hashes["hash_reranker_py"]
    hashes["diversity_sha256"] = hashes["hash_diversity_py"]
    hashes["eval_file_sha256"] = hashes["hash_eval_file"]
    return hashes

def get_git_metadata():
    try:
        commit_hash = subprocess.check_output(["git", "rev-parse", "HEAD"]).decode("utf-8").strip()
    except Exception:
        commit_hash = "unknown"
    try:
        status_out = subprocess.check_output(["git", "status", "--porcelain"]).decode("utf-8").strip()
        dirty = bool(status_out)
    except Exception:
        dirty = True
    return commit_hash, dirty

def run():
    args = parse_args()
    if args.max_retries is not None:
        os.environ["MAX_RETRIES_OVERRIDE"] = str(args.max_retries)

    max_retries = get_max_retries()
    enable_guard = os.getenv("ENABLE_GUARD", "1") == "1"

    # Determine mode
    if args.mode == "live":
        os.environ["LLM_CACHE_DISABLED"] = "1"
        mode = "live"
    elif args.mode == "cached":
        os.environ["LLM_CACHE_DISABLED"] = "0"
        mode = "cached"
    elif args.mode:
        mode = args.mode
    else:
        mode = "retries-off" if max_retries == 0 else "guard"

    llm_cache_disabled = os.getenv("LLM_CACHE_DISABLED", "0") == "1"
    max_retries_override = os.getenv("MAX_RETRIES_OVERRIDE")

    if args.eval_file:
        eval_file = args.eval_file
    elif args.slice2:
        eval_file = "data/slice_2_fresh.json"
    elif args.fresh:
        eval_file = "data/eval_set_fresh_v2.json"
    else:
        eval_file = "data/eval_set.json"

    real_model = _ROLE_CONFIG[Role.RUNTIME]["model"]
    model_slug = real_model.replace("/", "_")

    if args.output_file:
        out_file = args.output_file
    elif os.getenv("EVAL_OUTPUT_FILE"):
        out_file = os.getenv("EVAL_OUTPUT_FILE")
    else:
        out_file = f"{args.run_name}_{model_slug}_{mode}.jsonl"

    if os.path.dirname(out_file):
        os.makedirs(os.path.dirname(out_file), exist_ok=True)

    commit_hash, dirty = get_git_metadata()
    source_hashes = get_source_hashes(eval_file)

    # Resume key is (eval_id, model, mode)
    done_keys = set()
    if os.path.exists(out_file):
        with open(out_file, "r", encoding="utf-8") as f:
            for line in f:
                line_str = line.strip()
                if not line_str:
                    continue
                try:
                    d = json.loads(line_str)
                    # A query is completed if it produced an action other than "retry"
                    if d.get("action") in ("generate", "abstain", "precheck_abstain", "low_confidence_list") or d.get("api_failed"):
                        done_keys.add((d.get("eval_id"), d.get("model", real_model), d.get("mode", mode)))
                except json.JSONDecodeError:
                    continue

    with open(eval_file, "r", encoding="utf-8") as f:
        eval_items = json.load(f)
    eval_set = {(d.get("id") or d.get("query_id")): d for d in eval_items}

    filter_ids = args.eval_ids or os.getenv("EVAL_IDS")
    if filter_ids:
        target_eids = set(x.strip() for x in filter_ids.split(",") if x.strip())
        eval_set = {k: v for k, v in eval_set.items() if k in target_eids}

    print(f"Starting eval run: file={out_file} | model={real_model} | mode={mode} | commit={commit_hash} (dirty={dirty})")
    print(f"llm_cache_disabled={llm_cache_disabled} | max_retries_override={max_retries_override}")
    print(f"Total queries to evaluate: {len(eval_set)} (already completed: {len(done_keys)})")

    scoring_graph = build_scoring_graph()

    for eid, d in eval_set.items():
        if (eid, real_model, mode) in done_keys:
            print(f"Skipping {eid} (already completed in {out_file}).")
            continue

        print(f"Running {eid}...")
        query = d["query"]
        clear_call_token_log()
        initial_state = AgentState(query=query)

        api_failed = False
        attempt0_cands = []
        pending_tokens = []
        current_state = dict(initial_state.model_dump())
        retrieve_start = time.perf_counter()

        last_tokens_len = 0
        current_attempt = 0

        try:
            for step in scoring_graph.stream(initial_state.model_dump()):
                node_name = list(step.keys())[0]
                state_dict = step[node_name]
                if state_dict and isinstance(state_dict, dict):
                    current_state.update(state_dict)

                if node_name == "precheck":
                    if current_state.get("abstained"):
                        # Precheck abstained without retrieval
                        all_tokens = get_call_token_log()
                        call_tokens = all_tokens[last_tokens_len:]
                        last_tokens_len = len(all_tokens)
                        model_resp = call_tokens[-1]["model"] if call_tokens else real_model

                        row = {
                            "eval_id": eid,
                            "attempt": 0,
                            "query_used": query,
                            "retrieve_ms": 0.0,
                            "top1_score": None,
                            "top5": [],
                            "guard_on_top5": [],
                            "guard_off_top5": [],
                            "llm_label": None,
                            "action": "precheck_abstain",
                            "abstain_source": "precheck",
                            "abstain_node_called": False,
                            "abstain_reasoning": None,
                            "rewrite_raw": None,
                            "fallback_used": False,
                            "per_call_tokens": call_tokens,
                            "api_failed": False,
                            "model": model_resp,
                            "MAX_RETRIES": max_retries,
                            "ENABLE_GUARD": enable_guard,
                            "llm_cache_disabled": llm_cache_disabled,
                            "max_retries_override": max_retries_override,
                            "commit_hash": commit_hash,
                            "dirty": dirty,
                            "mode": mode,
                            **source_hashes
                        }
                        with open(out_file, "a", encoding="utf-8") as f_out:
                            f_out.write(json.dumps(row) + "\n")
                            f_out.flush()

                elif node_name == "rewrite":
                    retrieve_start = time.perf_counter()

                elif node_name == "retrieve":
                    retrieve_ms = (time.perf_counter() - retrieve_start) * 1000.0
                    current_attempt = current_state.get("retry_count", 0)

                    cands = current_state.get("candidates", [])
                    cands_on = current_state.get("candidates_guard_on", cands)
                    cands_off = current_state.get("candidates_guard_off", cands)

                    if not attempt0_cands and current_attempt == 0:
                        attempt0_cands = [dict(c) for c in cands]

                    # Save current attempt info for writing when confidence/routing finishes
                    current_retrieve_ms = retrieve_ms
                    current_cands = cands
                    current_cands_on = cands_on
                    current_cands_off = cands_off

                elif node_name == "confidence":
                    # Confidence check finished for this attempt
                    conf_label = current_state.get("confidence", "")
                    all_tokens = get_call_token_log()
                    call_tokens = all_tokens[last_tokens_len:]
                    last_tokens_len = len(all_tokens)
                    model_resp = call_tokens[-1]["model"] if call_tokens else real_model

                    # Determine action
                    if conf_label in ("HIGH", "MEDIUM"):
                        action = "generate"
                        abstain_source = "none"
                    elif current_attempt < max_retries:
                        action = "retry"
                        abstain_source = "none"
                    else:
                        # Budget exhausted, abstain node will decide
                        action = "pending_abstain"
                        abstain_source = "none"
                        pending_tokens = call_tokens

                    if action != "pending_abstain":
                        top1_sc = _get_candidate_score(current_cands[0]) if current_cands else None
                        top5_list = [[c["chunk_id"], c["incident_id"], _get_candidate_score(c)] for c in current_cands[:5]]
                        guard_on_list = [[c["chunk_id"], c["incident_id"], _get_candidate_score(c)] for c in current_cands_on[:5]]
                        guard_off_list = [[c["chunk_id"], c["incident_id"], _get_candidate_score(c)] for c in current_cands_off[:5]]

                        row = {
                            "eval_id": eid,
                            "attempt": current_attempt,
                            "query_used": current_state.get("rewritten_query") or query,
                            "retrieve_ms": round(current_retrieve_ms, 2),
                            "top1_score": top1_sc,
                            "top5": top5_list,
                            "guard_on_top5": guard_on_list,
                            "guard_off_top5": guard_off_list,
                            "llm_label": conf_label,
                            "action": action,
                            "abstain_source": abstain_source,
                            "abstain_node_called": False,
                            "abstain_reasoning": None,
                            "rewrite_raw": current_state.get("rewrite_raw"),
                            "fallback_used": current_state.get("fallback_used", False),
                            "per_call_tokens": call_tokens,
                            "api_failed": False,
                            "model": model_resp,
                            "MAX_RETRIES": max_retries,
                            "ENABLE_GUARD": enable_guard,
                            "llm_cache_disabled": llm_cache_disabled,
                            "max_retries_override": max_retries_override,
                            "commit_hash": commit_hash,
                            "dirty": dirty,
                            "mode": mode,
                            **source_hashes
                        }
                        with open(out_file, "a", encoding="utf-8") as f_out:
                            f_out.write(json.dumps(row) + "\n")
                            f_out.flush()

                elif node_name == "abstain":
                    # Abstain node resolved the budget-exhausted attempt
                    is_abstained = current_state.get("abstained", False)
                    is_low_conf = current_state.get("low_confidence", False)
                    if is_abstained:
                        action = "abstain"
                        abstain_source = "gate"
                    elif is_low_conf:
                        action = "low_confidence_list"
                        abstain_source = "none"
                    else:
                        action = "generate"
                        abstain_source = "none"

                    all_tokens = get_call_token_log()
                    call_tokens = all_tokens[last_tokens_len:]
                    last_tokens_len = len(all_tokens)
                    model_resp = call_tokens[-1]["model"] if call_tokens else real_model

                    top1_sc = _get_candidate_score(current_cands[0]) if current_cands else None
                    top5_list = [[c["chunk_id"], c["incident_id"], _get_candidate_score(c)] for c in current_cands[:5]]
                    guard_on_list = [[c["chunk_id"], c["incident_id"], _get_candidate_score(c)] for c in current_cands_on[:5]]
                    guard_off_list = [[c["chunk_id"], c["incident_id"], _get_candidate_score(c)] for c in current_cands_off[:5]]

                    row = {
                        "eval_id": eid,
                        "attempt": current_attempt,
                        "query_used": current_state.get("rewritten_query") or query,
                        "retrieve_ms": round(current_retrieve_ms, 2),
                        "top1_score": top1_sc,
                        "top5": top5_list,
                        "guard_on_top5": guard_on_list,
                        "guard_off_top5": guard_off_list,
                        "llm_label": current_state.get("confidence", "LOW"),
                        "action": action,
                        "abstain_source": abstain_source,
                        "abstain_node_called": True,
                        "abstain_reasoning": current_state.get("abstain_reasoning"),
                        "rewrite_raw": current_state.get("rewrite_raw"),
                        "fallback_used": current_state.get("fallback_used", False),
                        "per_call_tokens": pending_tokens + call_tokens,
                        "api_failed": False,
                        "model": model_resp,
                        "MAX_RETRIES": max_retries,
                        "ENABLE_GUARD": enable_guard,
                        "llm_cache_disabled": llm_cache_disabled,
                        "max_retries_override": max_retries_override,
                        "commit_hash": commit_hash,
                        "dirty": dirty,
                        "mode": mode,
                        "answer_text": current_state.get("answer"),
                        **source_hashes
                    }
                    with open(out_file, "a", encoding="utf-8") as f_out:
                        f_out.write(json.dumps(row) + "\n")
                        f_out.flush()


        except Exception as e:
            print(f"Error processing {eid}: {e}")
            traceback.print_exc()
            api_failed = True
            all_tokens = get_call_token_log()
            call_tokens = all_tokens[last_tokens_len:]
            row = {
                "eval_id": eid,
                "attempt": current_attempt,
                "query_used": query,
                "retrieve_ms": 0.0,
                "top1_score": None,
                "top5": [],
                "guard_on_top5": [],
                "guard_off_top5": [],
                "llm_label": None,
                "action": "error",
                "abstain_source": "none",
                "per_call_tokens": call_tokens,
                "api_failed": True,
                "error": repr(e),
                "error_type": type(e).__name__,
                "model": real_model,
                "MAX_RETRIES": max_retries,
                "ENABLE_GUARD": enable_guard,
                "llm_cache_disabled": llm_cache_disabled,
                "max_retries_override": max_retries_override,
                "commit_hash": commit_hash,
                "dirty": dirty,
                "mode": mode,
                **source_hashes
            }
            with open(out_file, "a", encoding="utf-8") as f_out:
                f_out.write(json.dumps(row) + "\n")
                f_out.flush()

        # Mark done
        done_keys.add((eid, real_model, mode))
        pace_sleep = float(os.getenv("EVAL_PACE_SLEEP", "1.0"))
        if pace_sleep > 0:
            time.sleep(pace_sleep)

if __name__ == "__main__":
    run()
