"""
scripts/run_ragas.py — End-to-end RAGAS evaluation script (runs in .venv-ragas, Python 3.11).

Follows docs/ragas_rules.md:
  - Pipeline: build_graph(), ENABLE_CANDIDATE_A=1, MAX_RETRIES_OVERRIDE=0,
              LLM_CACHE_DISABLED=1, GROQ_RATE_LIMIT=1
  - Reference: verbatim ## Root Cause section text read from data/postmortems/*.md
  - Metrics: context_precision, context_recall, faithfulness, answer_relevancy
  - Judge: Groq openai/gpt-oss-20b (temperature=0.0)
  - Embeddings: local sentence-transformers/all-MiniLM-L6-v2
"""
import argparse
import glob
import importlib.metadata
import json
import math
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional

# Enforce pre-registered environment flags BEFORE importing project modules
os.environ["ENABLE_CANDIDATE_A"] = "1"
os.environ["MAX_RETRIES_OVERRIDE"] = "0"
os.environ["LLM_CACHE_DISABLED"] = "1"
os.environ["GROQ_RATE_LIMIT"] = "1"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv

load_dotenv()

from langchain_core.callbacks import BaseCallbackHandler
from langchain_groq import ChatGroq
from langchain_huggingface import HuggingFaceEmbeddings
from ragas import EvaluationDataset, evaluate
from ragas.dataset_schema import SingleTurnSample
from ragas.embeddings.base import LangchainEmbeddingsWrapper
from ragas.llms.base import LangchainLLMWrapper
from ragas.metrics._answer_relevance import AnswerRelevancy
from ragas.metrics._context_precision import ContextPrecision
from ragas.metrics._context_recall import ContextRecall
from ragas.metrics._faithfulness import Faithfulness
from ragas.run_config import RunConfig

import services.llm as llm_mod
from services.agent import AgentState, build_graph
from services.ui_state import classify_terminal
from services.utils import norm_id


DEFAULT_QUERIES = [f"eval_{i:03d}" for i in range(1, 13)]


class JudgeTokenCounter(BaseCallbackHandler):
    """Thread-safe callback capturing Groq token usage from ChatGroq judge calls."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.prompt_tokens = 0
            self.completion_tokens = 0
            self.total_tokens = 0
            self.calls = 0

    def snapshot(self) -> Dict[str, int]:
        with self._lock:
            return {
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "total_tokens": self.total_tokens,
                "calls": self.calls,
            }

    def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        prompt_t = 0
        comp_t = 0
        total_t = 0

        llm_output = getattr(response, "llm_output", None) or {}
        token_usage = llm_output.get("token_usage") or {}
        if token_usage:
            prompt_t = int(token_usage.get("prompt_tokens") or 0)
            comp_t = int(token_usage.get("completion_tokens") or 0)
            total_t = int(token_usage.get("total_tokens") or (prompt_t + comp_t))
        else:
            # Fallback to message.usage_metadata if llm_output lacks token_usage
            for gen_list in getattr(response, "generations", []) or []:
                for gen in gen_list:
                    msg = getattr(gen, "message", None)
                    um = getattr(msg, "usage_metadata", None) if msg else None
                    if um:
                        prompt_t += int(um.get("input_tokens") or 0)
                        comp_t += int(um.get("output_tokens") or 0)
                        total_t += int(um.get("total_tokens") or 0)

        with self._lock:
            self.prompt_tokens += prompt_t
            self.completion_tokens += comp_t
            self.total_tokens += total_t
            self.calls += 1


def extract_root_cause(md_path: str) -> str:
    """Read verbatim ## Root Cause section from a postmortem markdown file."""
    with open(md_path, "r", encoding="utf-8") as f:
        text = f.read()

    match = re.search(
        r"^##\s+Root Cause\s*\r?\n(.*?)(?=^##\s+|\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    if not match:
        raise ValueError(f"Could not find '## Root Cause' section in {md_path}")
    return match.group(1).strip()


def build_title_to_md_map() -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for json_path in sorted(glob.glob("data/postmortems/*.json")):
        with open(json_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        md_path = json_path.replace(".json", ".md")
        mapping[meta["title"]] = md_path
    return mapping


def load_candidate_a_top1() -> Dict[str, str]:
    top1_map: Dict[str, str] = {}
    with open("results/phase2_candidate_a.jsonl", "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("set") == "eval_set":
                ret = row.get("retrieved_top5") or []
                top1_map[row["id"]] = norm_id(ret[0]["incident_id"]) if ret else ""
    return top1_map


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run RAGAS evaluation on Incident Investigator.")
    parser.add_argument(
        "--queries",
        nargs="+",
        default=DEFAULT_QUERIES,
        help="Query IDs to evaluate in order (default: eval_001..eval_012).",
    )
    parser.add_argument(
        "--output",
        default="results/ragas_smoke.jsonl",
        help="Output JSONL file path (default: results/ragas_smoke.jsonl).",
    )
    parser.add_argument(
        "--key-env",
        default="GROQ_API_KEY",
        help="Environment variable name containing the Groq API key to use (default: GROQ_API_KEY).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.key_env not in os.environ or not os.environ[args.key_env]:
        raise RuntimeError(f"Groq API key env var '{args.key_env}' is unset or empty.")
    os.environ["GROQ_API_KEY"] = os.environ[args.key_env]
    query_ids: List[str] = []
    for token in args.queries:
        for part in token.split(","):
            part = part.strip()
            if part:
                query_ids.append(part)

    print("=" * 80)
    print("RAGAS EVALUATION (Python " + sys.version.split()[0] + ")")
    print("=" * 80)

    # 1. Print package versions in this environment
    for pkg in ["ragas", "fastapi", "pydantic", "sentence-transformers"]:
        print(f"  {pkg}: {importlib.metadata.version(pkg)}")
    print(f"  Queries: {query_ids}")
    print(f"  Output:  {args.output}")
    print("  Pipeline flags: ENABLE_CANDIDATE_A=1, MAX_RETRIES_OVERRIDE=0, LLM_CACHE_DISABLED=1, GROQ_RATE_LIMIT=1")
    print("  Judge model: Groq openai/gpt-oss-20b (temperature=0.0)")
    print("  Embeddings: local sentence-transformers/all-MiniLM-L6-v2")
    print("=" * 80)

    with open("data/eval_set.json", "r", encoding="utf-8") as f:
        eval_by_id = {item["id"]: item for item in json.load(f)}

    title_to_md = build_title_to_md_map()
    candidate_a_top1 = load_candidate_a_top1()

    # Build LangGraph pipeline
    graph = build_graph()

    # Build RAGAS Judge LLM and local embeddings
    judge_cb = JudgeTokenCounter()
    groq_judge = ChatGroq(
        model="openai/gpt-oss-20b",
        temperature=0.0,
        max_tokens=4096,
        callbacks=[judge_cb],
    )
    ragas_llm = LangchainLLMWrapper(
        groq_judge,
        bypass_temperature=True,
        bypass_n=True,
    )
    hf_embeddings = HuggingFaceEmbeddings(model_name="sentence-transformers/all-MiniLM-L6-v2")
    ragas_embeddings = LangchainEmbeddingsWrapper(hf_embeddings)
    run_config = RunConfig(max_workers=1, max_retries=3, max_wait=60, timeout=120)

    metrics = [
        ContextPrecision(),
        ContextRecall(),
        Faithfulness(),
        AnswerRelevancy(),
    ]

    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)

    existing_rows: Dict[str, Dict[str, Any]] = {}
    if os.path.exists(args.output):
        with open(args.output, "r", encoding="utf-8") as in_f:
            for line in in_f:
                if not line.strip():
                    continue
                rec = json.loads(line)
                if "id" in rec:
                    existing_rows[rec["id"]] = rec

    total_pipeline_tokens = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "calls": 0}
    total_judge_tokens = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "calls": 0}

    rows_written = []

    for qid in query_ids:
        item = eval_by_id[qid]
        query_text = item["query"]
        exp_doc = item["expected_source_doc"]
        md_path = title_to_md[exp_doc]
        reference_text = extract_root_cause(md_path)

        print(f"\n--- Running {qid} ---")
        print(f"Query: {query_text}")
        print(f"Reference file: {md_path}")

        # 1. Execute production graph & capture pipeline tokens
        llm_mod.clear_call_token_log()
        final_state = graph.invoke(AgentState(query=query_text).model_dump())
        pipeline_calls = llm_mod.get_call_token_log()

        q_pipe_tokens = {
            "prompt_tokens": sum(int(c.get("prompt_tokens") or 0) for c in pipeline_calls),
            "completion_tokens": sum(int(c.get("completion_tokens") or 0) for c in pipeline_calls),
            "total_tokens": sum(int(c.get("total_tokens") or 0) for c in pipeline_calls),
            "calls": len(pipeline_calls),
        }
        for k in total_pipeline_tokens:
            total_pipeline_tokens[k] += q_pipe_tokens[k]

        candidates = final_state.get("candidates") or []
        contexts = [c.get("chunk_text", "") for c in candidates]
        top1_inc_id = norm_id(str(candidates[0].get("incident_id", ""))) if candidates else ""
        expected_cand_a_top1 = candidate_a_top1.get(qid, "")
        top1_match_status = "match" if (top1_inc_id and top1_inc_id == expected_cand_a_top1) else "mismatch"

        print(
            f"Top-1 incident: {top1_inc_id} vs candidate_a.jsonl={expected_cand_a_top1} -> {top1_match_status}"
        )

        raw_answer = final_state.get("raw_answer")
        answer = final_state.get("answer")
        terminal_state = classify_terminal(final_state)

        print(f"terminal_state: {terminal_state} | confidence: {final_state.get('confidence')} | abstained: {final_state.get('abstained')}")
        print(f"raw_answer: {raw_answer}")
        print(f"answer:     {answer}")
        print(f"Pipeline tokens ({qid}): {q_pipe_tokens}")

        # 2. Evaluate 4 RAGAS metrics individually to isolate errors & judge tokens
        sample = SingleTurnSample(
            user_input=query_text,
            retrieved_contexts=contexts,
            response=answer or "",
            reference=reference_text,
        )
        dataset = EvaluationDataset(samples=[sample])

        judge_cb.reset()
        metric_results: Dict[str, Dict[str, Any]] = {}

        for metric in metrics:
            m_name = metric.name
            try:
                res = evaluate(
                    dataset=dataset,
                    metrics=[metric],
                    llm=ragas_llm,
                    embeddings=ragas_embeddings,
                    run_config=run_config,
                    raise_exceptions=True,
                    show_progress=False,
                )
                val = res.scores[0].get(m_name)
                if val is None or (isinstance(val, float) and math.isnan(val)):
                    metric_results[m_name] = {"score": None, "error": "Metric returned NaN"}
                else:
                    metric_results[m_name] = {"score": float(val), "error": None}
            except Exception as exc:
                metric_results[m_name] = {"score": None, "error": f"{type(exc).__name__}: {exc}"}
            print(f"  {m_name}: {metric_results[m_name]}")
            time.sleep(2.0)

        q_judge_tokens = judge_cb.snapshot()
        for k in total_judge_tokens:
            total_judge_tokens[k] += q_judge_tokens[k]

        print(f"Judge tokens ({qid}):    {q_judge_tokens}")

        row = {
            "id": qid,
            "query": query_text,
            "expected_source_doc": exp_doc,
            "reference_file": md_path,
            "reference": reference_text,
            "raw_answer": raw_answer,
            "answer": answer,
            "confidence": final_state.get("confidence"),
            "abstained": final_state.get("abstained"),
            "terminal_state": terminal_state,
            "top1_incident_id": top1_inc_id,
            "candidate_a_top1_incident_id": expected_cand_a_top1,
            "top1_match": top1_match_status,
            "contexts": contexts,
            "pipeline_tokens": q_pipe_tokens,
            "judge_tokens": q_judge_tokens,
            "metrics": metric_results,
        }
        existing_rows[qid] = row
        with open(args.output, "w", encoding="utf-8") as out_f:
            for saved_row in existing_rows.values():
                out_f.write(json.dumps(saved_row, ensure_ascii=False) + "\n")
        rows_written.append(row)

    print("\n" + "=" * 80)
    print("SUMMARY")
    print("=" * 80)
    print(f"Queries evaluated: {len(rows_written)}")
    print(f"Total pipeline Groq tokens: {total_pipeline_tokens}")
    print(f"Total judge Groq tokens:    {total_judge_tokens}")
    combined_total = total_pipeline_tokens["total_tokens"] + total_judge_tokens["total_tokens"]
    print(f"Combined total Groq tokens: {combined_total}")
    print(f"Saved results to {args.output}")


if __name__ == "__main__":
    main()
