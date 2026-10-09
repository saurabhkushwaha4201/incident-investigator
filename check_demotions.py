import json
from db.database import SessionLocal
from models.db_models import Incident

db = SessionLocal()
incidents = db.query(Incident.id, Incident.title).all()
id_to_title = {str(i.id): i.title for i in incidents}
db.close()

with open("data/eval_set.json", "r", encoding="utf-8") as f:
    eval_data = json.load(f)
eval_dict = {e["id"]: e for e in eval_data if e["expected_source_doc"]}

all_rows = {}
with open("phase3_eval_results.jsonl", "r", encoding="utf-8") as f:
    for line in f:
        if line.strip():
            row = json.loads(line)
            all_rows[row["eval_id"]] = row

print("Queries in Top-5 but NOT Top-1:")
for qid, item in eval_dict.items():
    row = all_rows.get(qid)
    if not row: continue
    
    expected = item["expected_source_doc"].lower()
    cands = [id_to_title.get(cid, "").lower() for cid in row.get("candidate_incident_ids", [])]
    
    found_top5 = any(expected in t for t in cands)
    found_top1 = bool(cands) and (expected in cands[0])
    
    if found_top5 and not found_top1:
        print(f"{qid}: retry_count={row.get('retry_count')}, conf={row.get('confidence')}")
