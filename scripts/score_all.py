import json
import sys
import os

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from db.database import SessionLocal
from models.db_models import Incident
from services.utils import norm_id

def run():
    db = SessionLocal()
    with open("data/eval_set.json", "r", encoding="utf-8") as f:
        eval_set = {d["id"]: d for d in json.load(f)}
        
    incidents = db.query(Incident.id, Incident.title).all()
    title_to_id = {i.title: norm_id(i.id) for i in incidents}
    
    in_file = "phase3_eval_results_paced.jsonl"
    if not os.path.exists(in_file):
        print(f"Error: {in_file} not found. Run run_eval_phase3_paced.py first.")
        return
        
    results = {}
    with open(in_file, "r") as f:
        for line in f:
            d = json.loads(line)
            results[d["eval_id"]] = d
            
    print("=== FINAL SCORES (GUARD ON vs OFF) ===")
    
    # metrics: guard-on, guard-off, retries-disabled
    m = {
        "guard-on": {"top1": 0, "top5": 0, "abstain": 0},
        "guard-off": {"top1": 0, "top5": 0, "abstain": 0},
        "retry-off": {"top1": 0, "top5": 0, "abstain": 0}
    }
    
    scored_eids = [k for k, v in eval_set.items() if v.get("expected_source_doc")]
    unscored_eids = [k for k, v in eval_set.items() if not v.get("expected_source_doc")]
    
    print(f"{'Eval ID':10} | {'A0 Rk':5} | {'A0 T1 Score':11} | {'Retries':7} | {'Action':12} | {'Guard-ON':8} | {'Guard-OFF':9} | {'Abstain'}")
    print("-" * 90)
    
    for eid in sorted(results.keys()):
        if eid not in eval_set:
            continue
        res = results[eid]

        if res.get("api_failed"):
            print(f"{eid:10} | {'-':5} | {'-':11} | {'-':7} | {'api_failed':12} | {'-':8} | {'-':9} | -")
            continue

        a0_cands = res.get("attempt0_candidates", [])
        cands_on = res.get("final_candidates_guard_on", res.get("final_candidates", []))
        cands_off = res.get("final_candidates_guard_off", res.get("final_candidates", []))

        a0_top1_score = a0_cands[0].get("score", 0.0) if a0_cands else 0.0
        expected_title = eval_set[eid].get("expected_source_doc")
        expected_id = title_to_id.get(expected_title) if expected_title else None

        if expected_id:
            inc_ids_off = list(dict.fromkeys(norm_id(c["incident_id"]) for c in cands_off))
            rank_off = inc_ids_off.index(expected_id) + 1 if expected_id in inc_ids_off else -1

            inc_ids_on = list(dict.fromkeys(norm_id(c["incident_id"]) for c in cands_on))
            rank_on = inc_ids_on.index(expected_id) + 1 if expected_id in inc_ids_on else -1

            inc_ids_a0 = list(dict.fromkeys(norm_id(c["incident_id"]) for c in a0_cands))
            rank_a0 = inc_ids_a0.index(expected_id) + 1 if expected_id in inc_ids_a0 else -1

            if rank_off == 1: m["guard-off"]["top1"] += 1
            if 1 <= rank_off <= 5: m["guard-off"]["top5"] += 1
            if rank_on == 1: m["guard-on"]["top1"] += 1
            if 1 <= rank_on <= 5: m["guard-on"]["top5"] += 1
            if rank_a0 == 1: m["retry-off"]["top1"] += 1
            if 1 <= rank_a0 <= 5: m["retry-off"]["top5"] += 1
        else:
            rank_off = -1
            rank_on = -1
            rank_a0 = -1
            if res.get("abstained"):
                m["guard-on"]["abstain"] += 1
                m["guard-off"]["abstain"] += 1
                m["retry-off"]["abstain"] += 1

        retries = res.get("retry_count", 0)
        action = "retry" if retries > 0 else "none"
        if res.get("abstained"):
            action = "abstain"

        print(f"{eid:10} | {rank_a0:5} | {a0_top1_score:11.2f} | {retries:7} | {action:12} | {rank_on:8} | {rank_off:9} | {res.get('abstained')}")

    print("-" * 90)
    for k in ["guard-on", "guard-off", "retry-off"]:
        print(f"{k:10}: Top-1: {m[k]['top1']}/30  |  Top-5: {m[k]['top5']}/30  |  Abstain: {m[k]['abstain']}/5")

if __name__ == "__main__":
    run()
