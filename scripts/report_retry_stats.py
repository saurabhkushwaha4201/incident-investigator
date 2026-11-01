import argparse
import json
import os
import sys
import statistics

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from services.utils import norm_id

def parse_args():
    parser = argparse.ArgumentParser(description="Report Phase 3 retry statistics and latency")
    parser.add_argument("--results-file", type=str, required=True, help="Path to JSONL results file")
    parser.add_argument("--eval-file", type=str, required=True, help="Path to eval set JSON file")
    return parser.parse_args()

def run_report():
    args = parse_args()

    title_to_id = {}
    try:
        from db.database import SessionLocal
        from models.db_models import Incident
        db = SessionLocal()
        incidents = db.query(Incident.id, Incident.title).all()
        title_to_id = {i.title: norm_id(i.id) for i in incidents}
        db.close()
    except Exception as e:
        print(f"Warning: could not query db for incident titles: {e}")

    with open(args.eval_file, "r", encoding="utf-8") as f:
        eval_items = json.load(f)
    eval_set = {d["id"]: d for d in eval_items}

    all_rows = []
    rows_by_id = {}
    with open(args.results_file, "r", encoding="utf-8") as f:
        for line in f:
            line_str = line.strip()
            if not line_str:
                continue
            row = json.loads(line_str)
            all_rows.append(row)
            eid = row.get("eval_id")
            if eid not in rows_by_id:
                rows_by_id[eid] = []
            rows_by_id[eid].append(row)

    print("=== RETRY STATISTICS & PERFORMANCE REPORT ===")
    print(f"Results File: {args.results_file}")
    print(f"Eval File:    {args.eval_file}\n")

    # 1. Recovery on eval_014, eval_022, eval_028
    hard_ids = ["eval_014", "eval_022", "eval_028"]
    print("1. Recovery on Hard Queries (eval_014, eval_022, eval_028):")
    for hid in hard_ids:
        if hid not in rows_by_id or hid not in eval_set:
            print(f"  {hid:10}: not present in results or eval set")
            continue
        attempts = rows_by_id[hid]
        a0_row = next((r for r in attempts if r.get("attempt") == 0), attempts[0])
        final_row = max(attempts, key=lambda r: r.get("attempt", 0))

        expected_title = eval_set[hid].get("expected") or eval_set[hid].get("expected_source_doc")
        exp_id = title_to_id.get(expected_title)

        def get_rank(cands):
            if not exp_id or not cands: return -1
            incs = list(dict.fromkeys(norm_id(c[1]) for c in cands if len(c) > 1))
            return incs.index(exp_id) + 1 if exp_id in incs else -1

        r_a0 = get_rank(a0_row.get("top5", []))
        r_on = get_rank(final_row.get("guard_on_top5", final_row.get("top5", [])))
        r_off = get_rank(final_row.get("guard_off_top5", final_row.get("top5", [])))
        print(f"  {hid:10} -> Attempt 0 Rank: {r_a0:2d} | Guard-ON Rank: {r_on:2d} | Guard-OFF Rank: {r_off:2d}")

    # 2. Retry rate, Unnecessary retries, Demotions
    total_queries = len(rows_by_id)
    retried_queries = 0
    unnecessary_retries = 0
    demotions_guard_off = 0
    demotions_guard_on = 0

    for eid, attempts in rows_by_id.items():
        if eid not in eval_set:
            continue
        a0_row = next((r for r in attempts if r.get("attempt") == 0), attempts[0])
        final_row = max(attempts, key=lambda r: r.get("attempt", 0))
        max_att = final_row.get("attempt", 0)

        if max_att > 0:
            retried_queries += 1

        expected_title = eval_set[eid].get("expected") or eval_set[eid].get("expected_source_doc")
        exp_id = title_to_id.get(expected_title)

        if exp_id:
            def get_rank(cands):
                if not exp_id or not cands: return -1
                incs = list(dict.fromkeys(norm_id(c[1]) for c in cands if len(c) > 1))
                return incs.index(exp_id) + 1 if exp_id in incs else -1

            r_a0 = get_rank(a0_row.get("top5", []))
            r_on = get_rank(final_row.get("guard_on_top5", final_row.get("top5", [])))
            r_off = get_rank(final_row.get("guard_off_top5", final_row.get("top5", [])))

            if r_a0 == 1 and max_att > 0:
                unnecessary_retries += 1
            if r_a0 == 1 and r_off != 1:
                demotions_guard_off += 1
            if r_a0 == 1 and r_on != 1:
                demotions_guard_on += 1

    retry_rate = (retried_queries / total_queries * 100.0) if total_queries > 0 else 0.0
    print(f"\n2. Retry Dynamics (Total Evaluated Queries: {total_queries}):")
    print(f"  Retry Rate:             {retry_rate:.1f}% ({retried_queries}/{total_queries})")
    print(f"  Unnecessary Retries:    {unnecessary_retries}")
    print(f"  Top-1 Demotions (Guard OFF): {demotions_guard_off}")
    print(f"  Top-1 Demotions (Guard ON):  {demotions_guard_on}")

    # 3. retrieve_ms per attempt
    # Note: excluding the first row of the file as instructed
    warm_rows = all_rows[1:] if len(all_rows) > 1 else []
    retrieve_times = [r.get("retrieve_ms") for r in warm_rows if r.get("retrieve_ms") is not None and r.get("retrieve_ms") > 0]
    n_ret = len(retrieve_times)
    mean_ret = statistics.mean(retrieve_times) if n_ret > 0 else 0.0
    p50_ret = statistics.median(retrieve_times) if n_ret > 0 else 0.0

    print("\n3. Retrieval Latency per Attempt (retrieve_ms):")
    print("  Note: Excluded the first row of the file to account for cold start cache/model load.")
    print(f"  n:   {n_ret}")
    print(f"  mean: {mean_ret:.2f} ms")
    print(f"  p50:  {p50_ret:.2f} ms")

    # 4. Tokens per query
    tokens_per_query = [
        sum(
            c.get("total_tokens", 0)
            for r in rows
            for c in r.get("per_call_tokens", [])
        )
        for rows in rows_by_id.values()
    ]
    n_tok = len(tokens_per_query)
    total_tokens = sum(tokens_per_query)
    mean_tokens = statistics.mean(tokens_per_query) if n_tok > 0 else 0.0
    p50_tokens = statistics.median(tokens_per_query) if n_tok > 0 else 0.0

    print("\n4. Token Consumption per Query:")
    print(f"  total: {total_tokens}")
    print(f"  mean:  {mean_tokens:.1f}")
    print(f"  p50:   {p50_tokens:.1f}")

if __name__ == "__main__":
    run_report()

