"""
scripts/label_table.py — Compare Attempt 0 llm_label across Phase 3 evaluation runs on eval_set.json.

Runs compared:
1. results/retries_off_run1.jsonl
2. results/retries_off_run2.jsonl
3. results/main_guard_run1.jsonl
4. results/final_eval_set.jsonl
"""
import json
import os
import sys

RUN_FILES = [
    ("Run 1", "results/retries_off_run1.jsonl"),
    ("Run 2", "results/retries_off_run2.jsonl"),
    ("Main", "results/main_guard_run1.jsonl"),
    ("Final", "results/final_eval_set.jsonl"),
]


def load_attempt0_labels(file_path):
    labels = {}
    if not os.path.exists(file_path):
        return labels
    with open(file_path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            d = json.loads(line)
            eid = d.get("eval_id")
            att = d.get("attempt", 0)
            if att == 0 and eid not in labels:
                lbl = d.get("llm_label")
                if lbl is None and d.get("action") == "precheck_abstain":
                    lbl = "(precheck)"
                elif lbl is None:
                    lbl = "(none)"
                labels[eid] = lbl
    return labels


def main():
    run_labels = {name: load_attempt0_labels(path) for name, path in RUN_FILES}
    
    # Collect all eval_ids
    all_eids = set()
    for labels in run_labels.values():
        all_eids.update(labels.keys())
    sorted_eids = sorted(all_eids)

    print("=" * 65)
    print(f"{'Eval ID':10} | {'Run 1':10} | {'Run 2':10} | {'Main':10} | {'Final':10} | Differ?")
    print("-" * 65)

    differing_ids = []
    for eid in sorted_eids:
        r1 = run_labels["Run 1"].get(eid, "N/A")
        r2 = run_labels["Run 2"].get(eid, "N/A")
        mn = run_labels["Main"].get(eid, "N/A")
        fn = run_labels["Final"].get(eid, "N/A")

        vals = [r1, r2, mn, fn]
        diff = len(set(vals)) > 1
        if diff:
            differing_ids.append(eid)
        diff_str = "YES" if diff else "no"

        print(f"{eid:10} | {str(r1):10} | {str(r2):10} | {str(mn):10} | {str(fn):10} | {diff_str}")

    print("=" * 65)
    print(f"Total queries: {len(sorted_eids)}")
    print(f"Queries with differing labels across runs ({len(differing_ids)}):")
    for eid in differing_ids:
        print(f"  {eid}: Run 1={run_labels['Run 1'].get(eid)} | Run 2={run_labels['Run 2'].get(eid)} | Main={run_labels['Main'].get(eid)} | Final={run_labels['Final'].get(eid)}")


if __name__ == "__main__":
    main()

