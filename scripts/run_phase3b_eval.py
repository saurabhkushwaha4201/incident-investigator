"""
scripts/run_phase3b_eval.py — Pre-registered 3-arm generation evaluation for Phase 3b.

Evaluates data/eval_set_gen_v4.json across three arms:
  Arm A: Baseline (system=None, citation validator disabled)
  Arm B: Wiring Fix Only (system=INVESTIGATOR_SYSTEM_PROMPT, citation validator disabled)
  Arm C: Full Fix (system=INVESTIGATOR_SYSTEM_PROMPT, citation validator enabled)

Runs with:
  LLM_CACHE_DISABLED=1
  GROQ_RATE_LIMIT=1
  temperature=0.0
"""
import argparse
import json
import os
import subprocess
import sys
import time

if sys.stdout.encoding != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["LLM_CACHE_DISABLED"] = "1"
os.environ["GROQ_RATE_LIMIT"] = "1"
os.environ["PYTHONUTF8"] = "1"
os.environ["PYTHONUNBUFFERED"] = "1"
os.environ["HF_HUB_OFFLINE"] = "1"

import services.llm as llm
from services.agent import AgentState, build_graph, validate_citations


def safe_print(*args, **kwargs):
    try:
        print(*args, **kwargs)
    except Exception:
        try:
            safe_args = [str(a).encode("ascii", "replace").decode("ascii") for a in args]
            print(*safe_args, **kwargs)
        except Exception:
            pass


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


def run_arm(arm: str, queries: list[dict], output_file: str, query_ids: list[str] | None = None):
    arm = arm.upper()
    if arm not in ("A", "B", "C"):
        raise ValueError(f"Unknown arm: {arm}. Expected: A, B, or C")

    if arm == "A":
        os.environ["ENABLE_INVESTIGATOR_SYSTEM_PROMPT"] = "0"
        os.environ["ENABLE_CITATION_VALIDATOR"] = "0"
    elif arm == "B":
        os.environ["ENABLE_INVESTIGATOR_SYSTEM_PROMPT"] = "1"
        os.environ["ENABLE_CITATION_VALIDATOR"] = "0"
    elif arm == "C":
        os.environ["ENABLE_INVESTIGATOR_SYSTEM_PROMPT"] = "1"
        os.environ["ENABLE_CITATION_VALIDATOR"] = "1"

    commit_hash, dirty = get_git_info()
    model = os.getenv("RUNTIME_LLM_MODEL", "openai/gpt-oss-20b")
    graph = build_graph()

    safe_print(f"============================================================")
    safe_print(f"Starting Phase 3b Run: Arm {arm}")
    safe_print(f"System Prompt Enabled: {os.environ.get('ENABLE_INVESTIGATOR_SYSTEM_PROMPT')}")
    safe_print(f"Citation Validator Enabled: {os.environ.get('ENABLE_CITATION_VALIDATOR')}")
    safe_print(f"Model: {model} | Commit: {commit_hash} (dirty={dirty})")
    safe_print(f"Total queries to evaluate: {len(queries)}")
    safe_print(f"============================================================")

    results = []
    os.makedirs(os.path.dirname(output_file) or ".", exist_ok=True)

    with open(output_file, "w", encoding="utf-8") as out_f:
        for idx, item in enumerate(queries, 1):
            qid = item["id"]
            if query_ids and qid not in query_ids:
                continue

            q = item["query"]
            cat = item.get("category", "")
            safe_print(f"\n[{idx}/{len(queries)}] Query {qid} ({cat}): '{q[:60]}...'")

            tokens_before = len(llm.get_call_token_log())
            start_t = time.time()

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

                elapsed = time.time() - start_t
                call_tokens = llm.get_call_token_log()[tokens_before:]
                total_query_tokens = sum(t.get("total_tokens", 0) for t in call_tokens)

                confidence = current_state.get("confidence", "")
                abstained = current_state.get("abstained", False)
                answer = current_state.get("answer", "")
                candidates = current_state.get("candidates", [])

                # Run structural citation validation check for analysis
                is_valid_cit, cited_ids = validate_citations(answer, candidates)

                record = {
                    "eval_id": qid,
                    "query": q,
                    "category": cat,
                    "arm": arm,
                    "nodes_executed": nodes_executed,
                    "confidence": confidence,
                    "abstained": abstained,
                    "answer": answer,
                    "is_citation_valid": is_valid_cit,
                    "cited_ids": cited_ids,
                    "candidates_count": len(candidates),
                    "tokens": call_tokens,
                    "total_query_tokens": total_query_tokens,
                    "elapsed_sec": round(elapsed, 2),
                    "commit_hash": commit_hash,
                    "dirty": dirty,
                    "model": model,
                }
            except Exception as e:
                elapsed = time.time() - start_t
                call_tokens = llm.get_call_token_log()[tokens_before:]
                record = {
                    "eval_id": qid,
                    "query": q,
                    "category": cat,
                    "arm": arm,
                    "error": repr(e),
                    "tokens": call_tokens,
                    "elapsed_sec": round(elapsed, 2),
                    "commit_hash": commit_hash,
                    "dirty": dirty,
                    "model": model,
                }

            # ALWAYS write to disk before printing
            out_f.write(json.dumps(record, ensure_ascii=False) + "\n")
            out_f.flush()
            results.append(record)

            # Safe reporting
            if "error" in record:
                safe_print(f"  -> ERROR: {record['error']}")
            else:
                safe_print(f"  -> Nodes: {record['nodes_executed']} | Conf: {record['confidence']} | Abstained: {record['abstained']} | Citations Valid: {record['is_citation_valid']} (cited {record['cited_ids']})")
                safe_print(f"  -> Tokens: {record['total_query_tokens']} in {record['elapsed_sec']:.1f}s")
                ans = record.get("answer", "")
                if ans:
                    preview = ans.replace('\n', ' ')[:100]
                    safe_print(f"  -> Answer preview: {preview}...")

    safe_print(f"\n============================================================")
    safe_print(f"Arm {arm} completed. {len(results)} rows written to {output_file}")
    total_tokens = sum(r.get("total_query_tokens", 0) for r in results)
    safe_print(f"Total tokens consumed: {total_tokens}")
    safe_print(f"============================================================")
    return results


def main():
    parser = argparse.ArgumentParser(description="Run Phase 3b 3-Arm Generation Evaluation")
    parser.add_argument("--arm", choices=["A", "B", "C"], required=True, help="Arm to run (A, B, or C)")
    parser.add_argument("--eval-set", default="data/eval_set_gen_v4.json", help="Path to evaluation query set")
    parser.add_argument("--output", help="Output JSONL path (defaults to results/phase3b_arm<ARM>.jsonl)")
    parser.add_argument("--ids", nargs="+", help="Optional specific IDs to run (e.g. G01 G02 G03)")
    args = parser.parse_args()

    with open(args.eval_set, "r", encoding="utf-8") as f:
        queries = json.load(f)

    output_file = args.output or f"results/phase3b_arm{args.arm}.jsonl"
    run_arm(args.arm, queries, output_file, query_ids=args.ids)


if __name__ == "__main__":
    main()
