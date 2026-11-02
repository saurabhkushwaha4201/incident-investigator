"""
scripts/compare_phase3b_arms.py — Side-by-side comparison of Arm A, Arm B, and Arm C.
"""
import json
import sys

if sys.stdout.encoding != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

def load_arm(path):
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f]

armA = {r["eval_id"]: r for r in load_arm("results/phase3b_armA.jsonl")}
armB = {r["eval_id"]: r for r in load_arm("results/phase3b_armB.jsonl")}
armC = {r["eval_id"]: r for r in load_arm("results/phase3b_armC.jsonl")}

print("| Eval ID | Category | Arm A (No System, No Val) | Arm B (System Wired, No Val) | Arm C (System Wired + Validator) |")
print("| :--- | :--- | :--- | :--- | :--- |")

for qid, a in armA.items():
    b = armB[qid]
    c = armC[qid]
    cat = a.get("category", "")

    def summarize(r):
        conf = r.get("confidence") or "PRECHECK"
        abst = "Abstain" if r.get("abstained") else "Generated"
        cit = "Citations Valid" if r.get("is_citation_valid") else "No/Invalid Citations"
        nodes = "->".join(r.get("nodes_executed", []))
        return f"{conf} | {abst} | {cit}"

    print(f"| **{qid}** | `{cat}` | {summarize(a)} | {summarize(b)} | {summarize(c)} |")

print("\n\n=== Detailed Answer Inspection ===\n")
for qid, a in armA.items():
    b = armB[qid]
    c = armC[qid]
    print(f"--------------------------------------------------")
    print(f"QUERY [{qid}] ({a.get('category')}): {a['query']}")
    print(f"--------------------------------------------------")
    print(f"[Arm A Answer Preview]:\n{a.get('answer', '')[:250]}...\n")
    print(f"[Arm B Answer Preview (Cited: {b.get('cited_ids')})]:\n{b.get('answer', '')[:250]}...\n")
    print(f"[Arm C Answer (Abstained: {c.get('abstained')}, Cited: {c.get('cited_ids')})]:\n{c.get('answer', '')[:250]}...\n")
