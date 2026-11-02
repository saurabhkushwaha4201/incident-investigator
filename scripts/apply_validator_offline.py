import os
import sys
import json
import re

# Set offline for HuggingFace to use local cache immediately
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

# Set stdout encoding
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Ensure project root in sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.database import SessionLocal
from services.bm25_index import BM25Index
from services.retrieval import retrieve_hybrid
from services.reranker import rerank
from services.utils import norm_id
from services.agent import validate_citations

def inspect_candidates_storage(file_path):
    with open(file_path, "r", encoding="utf-8") as f:
        first_line = f.readline()
        if not first_line:
            return False, []
        data = json.loads(first_line)
        has_candidates = "candidates" in data
        keys = list(data.keys())
        return has_candidates, keys

def run_offline_validation():
    arm_a_path = os.path.join("results", "phase3b_armA.jsonl")
    arm_b_path = os.path.join("results", "phase3b_armB.jsonl")

    print("=" * 80)
    print("PHASE 3b: OFFLINE CITATION VALIDATOR (ARM A & ARM B)")
    print("=" * 80)

    # 1. Check storage of candidates
    has_cands_a, keys_a = inspect_candidates_storage(arm_a_path)
    has_cands_b, keys_b = inspect_candidates_storage(arm_b_path)

    print(f"[STORAGE CHECK]")
    print(f"  results/phase3b_armA.jsonl contains 'candidates': {has_cands_a}")
    print(f"  results/phase3b_armB.jsonl contains 'candidates': {has_cands_b}")
    print(f"  Fields stored in JSONL: {keys_a}")
    if not has_cands_a or not has_cands_b:
        print("  NOTICE: Candidate sets are NOT stored in results JSONL (only 'candidates_count' is stored).")
        print("  Proceeding by re-running deterministic hybrid retrieval + rerank list without LLM.\n")

    # 2. Setup DB and BM25 index
    db = SessionLocal()
    bm25_index = BM25Index(db)

    # Load Arm A and Arm B rows
    with open(arm_a_path, "r", encoding="utf-8") as f:
        rows_a = [json.loads(line) for line in f if line.strip()]

    with open(arm_b_path, "r", encoding="utf-8") as f:
        rows_b = [json.loads(line) for line in f if line.strip()]

    # Cache retrieval per query (without LLM)
    retrieval_cache = {}
    for r in rows_a:
        qid = r["eval_id"]
        qtext = r["query"]
        if qid not in retrieval_cache:
            raw_cands = retrieve_hybrid(db, qtext, bm25_index)
            ranked = rerank(qtext, raw_cands, top_k=40)
            capped = []
            seen = {}
            for c in ranked:
                inc_id = norm_id(c["incident_id"])
                if seen.get(inc_id, 0) < 2:
                    capped.append(c)
                    seen[inc_id] = seen.get(inc_id, 0) + 1
                if len(capped) == 5:
                    break
            retrieval_cache[qid] = capped

    db.close()

    # 3. Evaluate each arm
    for arm_name, rows in [("Arm A (No System Prompt, No Validator)", rows_a),
                           ("Arm B (System Prompt, No Validator)", rows_b)]:
        print("=" * 80)
        print(f"OFFLINE VALIDATION RESULTS: {arm_name}")
        print("=" * 80)
        print(f"{'Eval ID':<10} | {'Status':<14} | {'Has [incident:]':<16} | {'Cited IDs':<22} | {'In Cands?':<10} | {'Validator Pass':<14}")
        print("-" * 95)

        total_rows = len(rows)
        generated_count = 0
        abstained_count = 0
        has_bracket_count = 0
        validator_pass_count = 0
        id_not_in_cand_count = 0
        prefix_only_count = 0

        for r in rows:
            qid = r["eval_id"]
            ans = r.get("answer", "")
            abstained = r.get("abstained", False)
            candidates = retrieval_cache.get(qid, [])
            cand_inc_ids = set(norm_id(c["incident_id"]).lower() for c in candidates)

            if abstained or not ans or "I cannot find any relevant postmortems" in ans or "No relevant incident postmortems could be found" in ans:
                status = "Abstained/Reject"
                abstained_count += 1
                print(f"{qid:<10} | {status:<14} | {'N/A':<16} | {'None':<22} | {'N/A':<10} | {'N/A':<14}")
                continue

            generated_count += 1
            # Run offline validate_citations
            val_pass, cited_ids = validate_citations(ans, candidates)

            # Check raw regex matches
            raw_brackets = re.findall(r"\[incident:\s*([^\]]+)\]", ans, flags=re.IGNORECASE)
            has_brackets = len(raw_brackets) > 0
            if has_brackets:
                has_bracket_count += 1

            # Check if cited IDs are in candidate set
            in_cands = False
            if cited_ids:
                in_cands = all(norm_id(cid).lower() in cand_inc_ids for cid in cited_ids)
                if not in_cands:
                    id_not_in_cand_count += 1

            if val_pass:
                validator_pass_count += 1

            # Check for 8-char prefixes or markdown IDs
            alt_cits = re.findall(r"(?:incident|id)[:\s]+([0-9a-f]{8})(?![0-9a-f])", ans, flags=re.IGNORECASE)
            if not has_brackets and alt_cits:
                prefix_only_count += 1

            disp_cited = ",".join([c[:8] for c in (cited_ids or raw_brackets)]) or "None"
            print(f"{qid:<10} | {'Generated':<14} | {str(has_brackets):<16} | {disp_cited:<22} | {str(in_cands) if cited_ids else 'N/A':<10} | {str(val_pass):<14}")

        print("-" * 95)
        print(f"Summary for {arm_name}:")
        print(f"  Total queries: {total_rows}")
        print(f"  Abstained / Rejected before generation: {abstained_count}")
        print(f"  Generated answers reaching generator: {generated_count}")
        print(f"  Answers with [incident: <id>] brackets: {has_bracket_count} / {generated_count}")
        print(f"  Answers passing offline validate_citations: {validator_pass_count} / {generated_count}")
        print(f"  Answers with citations NOT in candidate set: {id_not_in_cand_count} / {generated_count}")
        print(f"  Answers with prefix-only/non-bracket citations: {prefix_only_count} / {generated_count}")
        print()

if __name__ == "__main__":
    run_offline_validation()
