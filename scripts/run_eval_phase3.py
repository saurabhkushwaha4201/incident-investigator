"""
scripts/run_eval_phase3.py — Phase 3 Evaluation (Agentic Retry Loop)

Measures the 4 targets defined in Phase 3 Decision 7:
1. recovery_count: eval_014, eval_022, eval_028 (correct doc in top-5)
2. abstain_accuracy: 5 insufficient-evidence queries (state.abstained == True)
3. regression_count: 27 Phase-2-correct queries (correct doc no longer in top-5)
4. retry_rate: % of all 35 queries that used >0 retries
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.agent import run_agent
from db.database import SessionLocal
from models.db_models import Incident

def load_eval_set():
    with open("data/eval_set.json", "r", encoding="utf-8") as f:
        return json.load(f)

def run():
    print("==================================================")
    print("PHASE 3 EVALUATION (Agentic Loop)")
    print("==================================================\n")

    db = SessionLocal()
    try:
        incidents = db.query(Incident.id, Incident.title).all()
        id_to_title = {str(i.id): i.title for i in incidents}
    finally:
        db.close()

    eval_data = load_eval_set()
    
    KNOWN_MISSES = {"eval_014", "eval_022", "eval_028"}
    
    scored_items = [e for e in eval_data if e["expected_source_doc"] is not None]
    unscored_items = [e for e in eval_data if e["expected_source_doc"] is None]
    
    # 1. Recovery
    recovery_count = 0
    # 3. Regressions
    regression_count = 0
    # 4. Retry rate (all 35 queries)
    retries_used = 0
    
    # Track top-5 and top-1 for general stats
    correct_top5 = 0
    correct_top1 = 0
    
    print(f"Running {len(eval_data)} queries (this will take a few minutes)...")
    
    for item in scored_items:
        qid = item["id"]
        query = item["query"]
        expected_title = item["expected_source_doc"]
        
        state = run_agent(query)
        if state.retry_count > 0:
            retries_used += 1
            
        retrieved_titles = [id_to_title.get(c["incident_id"], "") for c in state.candidates]
        found_in_top5 = any(expected_title.lower() in t.lower() for t in retrieved_titles)
        found_in_top1 = bool(retrieved_titles) and (expected_title.lower() in retrieved_titles[0].lower())
        
        if found_in_top5:
            correct_top5 += 1
        if found_in_top1:
            correct_top1 += 1
            
        if qid in KNOWN_MISSES:
            if found_in_top5:
                recovery_count += 1
                print(f"  [RECOVERY] {qid} recovered!")
            else:
                print(f"  [STILL MISSING] {qid}")
        else:
            if not found_in_top5:
                regression_count += 1
                print(f"  [REGRESSION] {qid} failed (was correct in Phase 2)")
                print(f"    Rewritten: {state.rewritten_query}")
                print(f"    Retries: {state.retry_count}, Confidence: {state.confidence}")

    # 2. Abstain Accuracy
    abstain_correct = 0
    for item in unscored_items:
        qid = item["id"]
        state = run_agent(item["query"])
        if state.retry_count > 0:
            retries_used += 1
            
        if state.abstained:
            abstain_correct += 1
        else:
            print(f"  [ABSTAIN FAIL] {qid} failed to abstain")
            print(f"    Confidence: {state.confidence}, Retry Count: {state.retry_count}")

    print("\n" + "="*50)
    print("PHASE 3 RESULTS")
    print("="*50)
    print(f"Recovery count (eval_014, 022, 028) : {recovery_count}/3 (Target: >=2)")
    print(f"Abstain accuracy (insufficient eq)  : {abstain_correct}/5 (Target: >=4)")
    print(f"Regression count (Phase 2 correct)  : {regression_count}   (Target: 0)")
    
    retry_rate = (retries_used / 35) * 100
    print(f"Retry rate (all 35 queries)         : {retries_used}/35 ({retry_rate:.1f}%)")
    
    total_scored = len(scored_items)
    print(f"\nOverall Top-5 Accuracy: {correct_top5}/{total_scored} ({correct_top5/total_scored*100:.1f}%) (Phase 2 Baseline: 90.0%)")
    print(f"Overall Top-1 Accuracy: {correct_top1}/{total_scored} ({correct_top1/total_scored*100:.1f}%) (Phase 2 Baseline: 76.7%)")

if __name__ == "__main__":
    run()
