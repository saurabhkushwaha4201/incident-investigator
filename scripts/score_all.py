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
    
    for eid in sorted(scored_eids):
        res = results.get(eid)
        if not res:
            continue
            
        if res.get("api_failed"):
            print(f"{eid:10} | {'-':5} | {'-':11} | {'-':7} | {'api_failed':12} | {'-':8} | {'-':9} | -")
            continue
            
        # Parse scores
        a0_cands = res.get("attempt0_candidates", [])
        final_cands = res.get("final_candidates", [])
        
        a0_top1_inc = norm_id(a0_cands[0]["incident_id"]) if a0_cands else None
        a0_top1_score = a0_cands[0].get("score", 0.0) if a0_cands else 0.0
        
        # Base rank (Guard OFF)
        inc_ids_off = list(dict.fromkeys(norm_id(c["incident_id"]) for c in final_cands))
        rank_off = inc_ids_off.index(expected_id) + 1 if expected_id in inc_ids_off else -1
        
        # Retry-disabled rank (A0 rank)
        inc_ids_a0 = list(dict.fromkeys(norm_id(c["incident_id"]) for c in a0_cands))
        rank_a0 = inc_ids_a0.index(expected_id) + 1 if expected_id in inc_ids_a0 else -1
        
        # Guard ON logic
        guarded_cands = list(final_cands)
        if res.get("retry_count", 0) > 0 and a0_top1_inc and guarded_cands:
            # 1. Chunk found only on retry takes rank 1 only if score >= a0_top1_score + 2.0
            top1_cand = guarded_cands[0]
            top1_inc = norm_id(top1_cand["incident_id"])
            top1_score = top1_cand.get("score", 0.0)
            
            # Was it found in attempt 0?
            in_a0 = any(norm_id(c["incident_id"]) == top1_inc for c in a0_cands)
            
            if not in_a0 and top1_score < (a0_top1_score + 2.0):
                # Demote it (swap with A0 top1 if possible, or just move down)
                # The rule: "takes rank 1 only if...". If not, we should probably insert A0 top-1 at Rank 1?
                # Actually, if we just pull the A0 top1 chunk to Rank 1:
                # Find A0 top-1 in final candidates
                a0_idx = next((i for i, c in enumerate(guarded_cands) if norm_id(c["incident_id"]) == a0_top1_inc), -1)
                if a0_idx != -1:
                    # Swap them
                    guarded_cands[0], guarded_cands[a0_idx] = guarded_cands[a0_idx], guarded_cands[0]
                else:
                    # Insert A0 top1 at rank 1
                    guarded_cands.insert(0, a0_cands[0])
                    guarded_cands = guarded_cands[:5]
            
            # 2. Attempt-0 top-1 chunk stays in the top 5
            # Re-check if a0_top1 is in top 5
            top5_incs = [norm_id(c["incident_id"]) for c in guarded_cands[:5]]
            if a0_top1_inc not in top5_incs:
                # Insert at rank 5
                if len(guarded_cands) >= 5:
                    guarded_cands.insert(4, a0_cands[0])
                    guarded_cands = guarded_cands[:5]
                else:
                    guarded_cands.append(a0_cands[0])
                    
        inc_ids_on = list(dict.fromkeys(norm_id(c["incident_id"]) for c in guarded_cands))
        rank_on = inc_ids_on.index(expected_id) + 1 if expected_id in inc_ids_on else -1
        
        # Track metrics
        if rank_off == 1: m["guard-off"]["top1"] += 1
        if 1 <= rank_off <= 5: m["guard-off"]["top5"] += 1
        
        if rank_on == 1: m["guard-on"]["top1"] += 1
        if 1 <= rank_on <= 5: m["guard-on"]["top5"] += 1
        
        if rank_a0 == 1: m["retry-off"]["top1"] += 1
        if 1 <= rank_a0 <= 5: m["retry-off"]["top5"] += 1
        
        # Print row
        retries = res.get("retry_count", 0)
        action = "retry" if retries > 0 else "none"
        if res.get("abstained"): action = "abstain"
        
        print(f"{eid:10} | {rank_a0:5} | {a0_top1_score:11.2f} | {retries:7} | {action:12} | {rank_on:8} | {rank_off:9} | {res.get('abstained')}")
        
    print("-" * 90)
    for k in ["guard-on", "guard-off", "retry-off"]:
        print(f"{k:10}: Top-1: {m[k]['top1']}/30  |  Top-5: {m[k]['top5']}/30")

if __name__ == "__main__":
    run()
