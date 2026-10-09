import json

for eval_id in ["eval_014", "eval_022", "eval_028"]:
    print(f"\n--- {eval_id} ---")
    for pass_num, path in enumerate(["phase3_eval_results_pass1.jsonl", "phase3_eval_results_pass2.jsonl", "phase3_eval_results_pass3.jsonl"], 1):
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip(): continue
                    row = json.loads(line)
                    if row["eval_id"] == eval_id:
                        print(f"Pass {pass_num}: {row.get('rewritten_query')}")
        except Exception as e:
            pass
