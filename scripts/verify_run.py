import argparse
import json
import os
import sys

def parse_args():
    parser = argparse.ArgumentParser(description="Verify evaluation run JSONL integrity")
    parser.add_argument("--results-file", type=str, required=True, help="Path to JSONL results file")
    parser.add_argument("--eval-file", type=str, required=True, help="Path to eval set JSON file")
    parser.add_argument("--expect-retries-override", type=str, default="0", choices=["0", "null", "None"], help="Expected value of max_retries_override")
    return parser.parse_args()

def verify():
    args = parse_args()

    if not os.path.exists(args.eval_file):
        print(f"FAIL: eval file not found: {args.eval_file}")
        return

    if not os.path.exists(args.results_file):
        print(f"FAIL: results file not found: {args.results_file}")
        return

    with open(args.eval_file, "r", encoding="utf-8") as f:
        eval_items = json.load(f)
    eval_ids = [d["id"] for d in eval_items]
    eval_id_set = set(eval_ids)

    rows_by_id = {}
    all_rows = []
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

    print(f"Verifying {args.results_file} against {args.eval_file}...")

    # Check 1: every eval_id in the eval file has rows; none missing, none extra
    found_ids = set(rows_by_id.keys())
    missing_ids = sorted(list(eval_id_set - found_ids))
    extra_ids = sorted(list(found_ids - eval_id_set))
    if not missing_ids and not extra_ids:
        print("CHECK 1 (Coverage - all ids present, no extras): PASS")
    else:
        print(f"CHECK 1 (Coverage): FAIL - missing: {missing_ids}, extra: {extra_ids}")

    # Check 2: each id has exactly one terminal row (generate, abstain, precheck_abstain, error, low_confidence_list), and it is the last row for that id
    terminal_actions = {"generate", "abstain", "precheck_abstain", "error", "low_confidence_list"}
    c2_failures = []
    for eid, rows in sorted(rows_by_id.items()):
        terminal_indices = [i for i, r in enumerate(rows) if r.get("action") in terminal_actions]
        if len(terminal_indices) != 1 or terminal_indices[0] != len(rows) - 1:
            c2_failures.append(eid)
    if not c2_failures:
        print("CHECK 2 (Terminal row is unique and last): PASS")
    else:
        print(f"CHECK 2 (Terminal row): FAIL - offending ids: {c2_failures}")

    # Check 3: attempts ascending per id; max attempt <= 2;
    # and max(attempt) per id <= MAX_RETRIES recorded in the row's own metadata.
    c3_failures = []
    for eid, rows in sorted(rows_by_id.items()):
        attempts_vals = [r.get("attempt") for r in rows if "attempt" in r]
        if attempts_vals != sorted(attempts_vals):
            c3_failures.append(f"{eid}(not ascending: {attempts_vals})")
            continue
        if any(a > 2 for a in attempts_vals):
            c3_failures.append(f"{eid}(attempt > 2: {attempts_vals})")
            continue
        # Check each row: attempt must not exceed the MAX_RETRIES recorded in that row.
        for r in rows:
            row_attempt = r.get("attempt")
            row_max = r.get("MAX_RETRIES")
            if row_attempt is not None and row_max is not None:
                if row_attempt > row_max:
                    c3_failures.append(
                        f"{eid}(attempt={row_attempt} > MAX_RETRIES={row_max})"
                    )
                    break
    if not c3_failures:
        print("CHECK 3 (Attempts ascending, <= 2, and <= MAX_RETRIES): PASS")
    else:
        print(f"CHECK 3 (Attempts): FAIL - offending ids: {c3_failures}")

    # Check 4: all rows: dirty == false, llm_cache_disabled == true,
    # max_retries_override equals expected value ("0" or null);
    # one commit_hash and one value per hash_* field across file
    expected_override = None if args.expect_retries_override in ("null", "None") else str(args.expect_retries_override)
    c4_dirty_fail = []
    c4_cache_fail = []
    c4_override_fail = []
    commit_hashes = set()
    hash_fields_values = {}

    for row in all_rows:
        eid = row.get("eval_id")
        if row.get("dirty") is not False:
            c4_dirty_fail.append(eid)
        if row.get("llm_cache_disabled") is not True:
            c4_cache_fail.append(eid)
        actual_override = row.get("max_retries_override")
        if actual_override != expected_override:
            c4_override_fail.append(f"{eid}(got {actual_override}, expected {expected_override})")
        if "commit_hash" in row:
            commit_hashes.add(row["commit_hash"])
        for k, v in row.items():
            if k.startswith("hash_"):
                if k not in hash_fields_values:
                    hash_fields_values[k] = set()
                hash_fields_values[k].add(v)

    c4_pass = True
    if c4_dirty_fail:
        print(f"CHECK 4a (dirty == false): FAIL - offending ids: {c4_dirty_fail[:5]}")
        c4_pass = False
    else:
        print("CHECK 4a (dirty == false): PASS")

    if c4_cache_fail:
        print(f"CHECK 4b (llm_cache_disabled == true): FAIL - offending ids: {c4_cache_fail[:5]}")
        c4_pass = False
    else:
        print("CHECK 4b (llm_cache_disabled == true): PASS")

    if c4_override_fail:
        print(f"CHECK 4c (max_retries_override == {expected_override}): FAIL - offending: {c4_override_fail[:5]}")
        c4_pass = False
    else:
        print(f"CHECK 4c (max_retries_override == {expected_override}): PASS")

    if len(commit_hashes) <= 1:
        print(f"CHECK 4d (single commit_hash): PASS ({list(commit_hashes)})")
    else:
        print(f"CHECK 4d (single commit_hash): FAIL - multiple hashes found: {commit_hashes}")
        c4_pass = False

    hash_var_fails = {k: v for k, v in hash_fields_values.items() if len(v) > 1}
    if not hash_var_fails:
        print("CHECK 4e (consistent hash_* fields across file): PASS")
    else:
        print(f"CHECK 4e (hash_* fields): FAIL - variances found: {hash_var_fails}")
        c4_pass = False

    # Check 5: api_failed rows: list eval_id, error_type, error
    failed_rows = [r for r in all_rows if r.get("api_failed")]
    if not failed_rows:
        print("CHECK 5 (api_failed rows): PASS (0 failed rows)")
    else:
        print(f"CHECK 5 (api_failed rows): {len(failed_rows)} failed rows found:")
        for r in failed_rows:
            print(f"  eval_id: {r.get('eval_id')}, error_type: {r.get('error_type')}, error: {r.get('error')}")

    # Check 6: per_call_tokens length: precheck_abstain >= 1; generate rows without abstain node >= 2; abstain-node rows >= 3
    c6_failures = []
    for row in all_rows:
        eid = row.get("eval_id")
        action = row.get("action")
        tokens = row.get("per_call_tokens", [])
        num_tokens = len(tokens)
        abstain_called = row.get("abstain_node_called", False)

        if action == "precheck_abstain":
            if num_tokens < 1:
                c6_failures.append(f"{eid}(precheck_abstain tokens len={num_tokens})")
        elif action == "generate" and not abstain_called:
            if num_tokens < 2:
                c6_failures.append(f"{eid}(generate without abstain tokens len={num_tokens})")
        elif action in ("abstain", "low_confidence_list") or abstain_called:
            if num_tokens < 3:
                c6_failures.append(f"{eid}(abstain-node tokens len={num_tokens})")

    if not c6_failures:
        print("CHECK 6 (per_call_tokens length): PASS")
    else:
        print(f"CHECK 6 (per_call_tokens length): FAIL - offending: {c6_failures}")

    # Check 7: duplicate (eval_id, attempt, action)
    seen_triples = set()
    dup_triples = []
    for row in all_rows:
        triple = (row.get("eval_id"), row.get("attempt"), row.get("action"))
        if triple in seen_triples:
            dup_triples.append(triple)
        seen_triples.add(triple)

    if not dup_triples:
        print("CHECK 7 (duplicate eval_id, attempt, action): PASS")
    else:
        print(f"CHECK 7 (duplicates): FAIL - {dup_triples}")

    # Check 8: tokens per query and total
    tokens_per_query = {}
    for eid, rows in rows_by_id.items():
        total_q = sum(
            c.get("total_tokens", 0)
            for r in rows
            for c in r.get("per_call_tokens", [])
        )
        tokens_per_query[eid] = total_q
    total_file_tokens = sum(tokens_per_query.values())
    mean_tokens = (total_file_tokens / len(tokens_per_query)) if tokens_per_query else 0.0
    top5_queries = sorted(tokens_per_query.items(), key=lambda x: x[1], reverse=True)[:5]

    print("CHECK 8 (Token accounting): PASS")
    print(f"  Total queries: {len(tokens_per_query)} | Total tokens: {total_file_tokens} | Mean per query: {mean_tokens:.1f}")
    print("  Five largest queries:")
    for eid, tok in top5_queries:
        print(f"    {eid:12} : {tok} tokens")

if __name__ == "__main__":
    verify()

