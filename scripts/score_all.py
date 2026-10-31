import json
import sys
import os
import argparse

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from db.database import SessionLocal
from models.db_models import Incident
from services.utils import norm_id


def parse_args():
    parser = argparse.ArgumentParser(description="Score Phase 3 evaluation results")
    parser.add_argument("--eval-file", type=str, default="data/eval_set.json", help="Path to eval set JSON")
    parser.add_argument("--results-file", type=str, default=None, help="Path to JSONL results file")
    return parser.parse_args()


def load_eval(eval_file):
    """Load eval set and split into answerable / unanswerable.

    Returns
    -------
    eval_set : dict[str, dict]   (id -> item)
    answerable_eids : list[str]
    unanswerable_eids : list[str]
    """
    with open(eval_file, "r", encoding="utf-8") as f:
        eval_items = json.load(f)
    eval_set = {d["id"]: d for d in eval_items}

    answerable_eids = []
    unanswerable_eids = []
    for eid, d in eval_set.items():
        exp = d.get("expected") if "expected" in d else d.get("expected_source_doc")
        if exp is not None and str(exp).strip() != "":
            answerable_eids.append(eid)
        else:
            unanswerable_eids.append(eid)

    return eval_set, answerable_eids, unanswerable_eids


def load_rows(results_file):
    """Load all rows from a JSONL results file, grouped by eval_id.

    Returns
    -------
    dict[str, list[dict]]  (eval_id -> list of rows in file order)
    """
    results_by_eid = {}
    with open(results_file, "r", encoding="utf-8") as f:
        for line in f:
            line_str = line.strip()
            if not line_str:
                continue
            row = json.loads(line_str)
            eid = row["eval_id"]
            if eid not in results_by_eid:
                results_by_eid[eid] = []
            results_by_eid[eid].append(row)
    return results_by_eid


def classify_row(eid, rows, eval_set, title_to_id):
    """Classify a single eval_id result.

    Parameters
    ----------
    eid         : str
    rows        : list[dict]  (all rows for this eval_id, file order)
    eval_set    : dict[str, dict]
    title_to_id : dict[str, str]  (incident title -> normalised id)

    Returns
    -------
    dict with keys:
        rank_a0, rank_on, rank_off   int  (-1 = miss / abstained)
        retries                      int
        action                       str
        abstain_src                  str
        api_failed                   bool
        is_abstained                 bool
        answerable                   bool
        label                        str  (expected title or "")
    """
    a0_row = next((r for r in rows if r.get("attempt") == 0), rows[0])
    final_row = max(rows, key=lambda r: r.get("attempt", 0))

    api_failed = bool(final_row.get("api_failed"))
    if api_failed:
        return {
            "rank_a0": -1,
            "rank_on": -1,
            "rank_off": -1,
            "retries": -1,
            "action": "api_failed",
            "abstain_src": "none",
            "api_failed": True,
            "is_abstained": False,
            "answerable": False,
            "label": "",
        }

    a0_cands = a0_row.get("top5", [])
    cands_on = final_row.get("guard_on_top5", final_row.get("top5", []))
    cands_off = final_row.get("guard_off_top5", final_row.get("top5", []))

    retries = final_row.get("attempt", 0)
    action = final_row.get("action", "")
    abstain_src = final_row.get("abstain_source", "none")
    is_abstained = action in ("abstain", "precheck_abstain")

    d_eval = eval_set.get(eid, {})
    expected_title = d_eval.get("expected") if "expected" in d_eval else d_eval.get("expected_source_doc")
    expected_id = title_to_id.get(expected_title) if expected_title else None
    answerable = expected_id is not None

    rank_a0 = -1
    rank_on = -1
    rank_off = -1

    if answerable and not is_abstained:
        inc_ids_on = list(dict.fromkeys(norm_id(c[1]) for c in cands_on if len(c) > 1))
        rank_on = inc_ids_on.index(expected_id) + 1 if expected_id in inc_ids_on else -1

        inc_ids_off = list(dict.fromkeys(norm_id(c[1]) for c in cands_off if len(c) > 1))
        rank_off = inc_ids_off.index(expected_id) + 1 if expected_id in inc_ids_off else -1

        inc_ids_a0 = list(dict.fromkeys(norm_id(c[1]) for c in a0_cands if len(c) > 1))
        rank_a0 = inc_ids_a0.index(expected_id) + 1 if expected_id in inc_ids_a0 else -1

    return {
        "rank_a0": rank_a0,
        "rank_on": rank_on,
        "rank_off": rank_off,
        "retries": retries,
        "action": action,
        "abstain_src": abstain_src,
        "api_failed": api_failed,
        "is_abstained": is_abstained,
        "answerable": answerable,
        "label": expected_title or "",
    }


def run():
    args = parse_args()
    db = SessionLocal()
    incidents = db.query(Incident.id, Incident.title).all()
    title_to_id = {i.title: norm_id(i.id) for i in incidents}
    db.close()

    eval_set, answerable_eids, unanswerable_eids = load_eval(args.eval_file)

    # Identify results file
    results_file = args.results_file
    if not results_file:
        # Check standard default filenames
        candidates = [
            "phase3_eval_openai_gpt-oss-20b_guard.jsonl",
            "phase3_eval_results_paced.jsonl"
        ]
        for c in candidates:
            if os.path.exists(c):
                results_file = c
                break

    if not results_file or not os.path.exists(results_file):
        print(f"Error: Results file not found. Specify with --results-file.")
        return

    results_by_eid = load_rows(results_file)

    total_ans = len(answerable_eids)
    total_unans = len(unanswerable_eids)

    m = {
        "guard-on": {"top1": 0, "top5": 0},
        "guard-off": {"top1": 0, "top5": 0},
        "retry-off": {"top1": 0, "top5": 0},
    }
    abstain_counts = {"total": 0, "precheck": 0, "gate": 0, "flagged": 0}
    false_abstain_counts = {"total": 0, "precheck": 0, "gate": 0}

    print(f"=== EVALUATION REPORT ===")
    print(f"Eval File:    {args.eval_file} (Answerable: {total_ans}, Unanswerable: {total_unans})")
    print(f"Results File: {results_file} (Evaluated queries: {len(results_by_eid)})\n")

    print(f"{'Eval ID':10} | {'A0 Rk':5} | {'A0 T1 Score':11} | {'Retries':7} | {'Action':16} | {'Guard-ON':8} | {'Guard-OFF':9} | {'Abstain Src'}")
    print("-" * 95)

    for eid in sorted(results_by_eid.keys()):
        if eid not in eval_set:
            continue
        attempts = results_by_eid[eid]
        a0_row = next((r for r in attempts if r.get("attempt") == 0), attempts[0])
        final_row = max(attempts, key=lambda r: r.get("attempt", 0))

        if final_row.get("api_failed"):
            print(f"{eid:10} | {'-':5} | {'-':11} | {'-':7} | {'api_failed':16} | {'-':8} | {'-':9} | -")
            continue

        cl = classify_row(eid, attempts, eval_set, title_to_id)

        rank_a0 = cl["rank_a0"]
        rank_on = cl["rank_on"]
        rank_off = cl["rank_off"]
        retries = cl["retries"]
        action = cl["action"]
        abstain_src = cl["abstain_src"]
        is_abstained = cl["is_abstained"]
        answerable = cl["answerable"]

        a0_top1_score = a0_row.get("top1_score")
        if a0_top1_score is None:
            a0_top1_score = 0.0

        if answerable:
            if is_abstained:
                false_abstain_counts["total"] += 1
                if abstain_src == "precheck":
                    false_abstain_counts["precheck"] += 1
                elif abstain_src == "gate":
                    false_abstain_counts["gate"] += 1
            else:
                if rank_on == 1: m["guard-on"]["top1"] += 1
                if 1 <= rank_on <= 5: m["guard-on"]["top5"] += 1
                if rank_off == 1: m["guard-off"]["top1"] += 1
                if 1 <= rank_off <= 5: m["guard-off"]["top5"] += 1
                if rank_a0 == 1: m["retry-off"]["top1"] += 1
                if 1 <= rank_a0 <= 5: m["retry-off"]["top5"] += 1
        else:
            if is_abstained:
                abstain_counts["total"] += 1
                if abstain_src == "precheck":
                    abstain_counts["precheck"] += 1
                elif abstain_src == "gate":
                    abstain_counts["gate"] += 1
            elif action == "low_confidence_list":
                abstain_counts["flagged"] += 1

        print(f"{eid:10} | {rank_a0:5} | {a0_top1_score:11.2f} | {retries:7} | {action:16} | {rank_on:8} | {rank_off:9} | {abstain_src}")

    print("-" * 95)
    print("SUMMARY METRICS:")
    if total_ans > 0:
        print(f"Guard-ON:  Top-1: {m['guard-on']['top1']:2d}/{total_ans}  |  Top-5: {m['guard-on']['top5']:2d}/{total_ans}")
        print(f"Guard-OFF: Top-1: {m['guard-off']['top1']:2d}/{total_ans}  |  Top-5: {m['guard-off']['top5']:2d}/{total_ans}")
        print(f"Retry-OFF: Top-1: {m['retry-off']['top1']:2d}/{total_ans}  |  Top-5: {m['retry-off']['top5']:2d}/{total_ans}")
        print(f"False Abstains on Answerable ({total_ans}): {false_abstain_counts['total']}/{total_ans} (precheck: {false_abstain_counts['precheck']}, gate: {false_abstain_counts['gate']})")
    if total_unans > 0:
        flagged_str = f" [flagged: {abstain_counts.get('flagged', 0)}]" if abstain_counts.get("flagged", 0) > 0 else ""
        print(f"Abstains on Unanswerable ({total_unans}):   {abstain_counts['total']}/{total_unans} (precheck: {abstain_counts['precheck']}, gate: {abstain_counts['gate']}){flagged_str}")


if __name__ == "__main__":
    run()
