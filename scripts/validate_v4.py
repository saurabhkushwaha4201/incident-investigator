"""
scripts/validate_v4.py — Validation script for data/eval_set_blind_v4.json.

Checks:
  1. DB verification: each expected_incident_id exists with exact matching title in PostgreSQL.
  2. Counts per postmortem, per service, and per tier.
  3. Duplicate ID check.
  4. Query overlap: token-Jaccard similarity against all queries in eval_set.json, fresh_v2, and blind_v3.
"""
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.database import SessionLocal
from models.db_models import Incident


def tokenize(text: str) -> set[str]:
    return set(re.findall(r"\b\w+\b", text.lower()))


def jaccard(set_a: set[str], set_b: set[str]) -> float:
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


def main():
    print("=" * 60)
    print("VALIDATION OF data/eval_set_blind_v4.json")
    print("=" * 60)

    with open("data/eval_set_blind_v4.json", "r", encoding="utf-8") as f:
        v4_items = json.load(f)

    db = SessionLocal()
    db_incidents = {str(i.id): i.title for i in db.query(Incident.id, Incident.title).all()}
    db.close()

    print(f"\nTotal queries in v4: {len(v4_items)}")

    # 1. DB Verification
    db_mismatches = []
    missing_ids = []
    for item in v4_items:
        qid = item["id"]
        exp_id = item["expected_incident_id"]
        exp_title = item["expected_source_doc"]

        if exp_id not in db_incidents:
            missing_ids.append((qid, exp_id))
        elif db_incidents[exp_id] != exp_title:
            db_mismatches.append((qid, exp_id, exp_title, db_incidents[exp_id]))

    print(f"Missing IDs in DB: {len(missing_ids)}")
    if missing_ids:
        for m in missing_ids:
            print(f"  {m[0]}: {m[1]}")

    print(f"Title mismatches against DB: {len(db_mismatches)}")
    if db_mismatches:
        for m in db_mismatches:
            print(f"  {m[0]}: expected '{m[2]}' vs DB '{m[3]}'")

    # 2. Duplicate IDs
    ids = [item["id"] for item in v4_items]
    dup_ids = [k for k, v in Counter(ids).items() if v > 1]
    print(f"Duplicate query IDs: {len(dup_ids)}")
    if dup_ids:
        print(f"  Duplicates: {dup_ids}")

    # 3. Counts per postmortem
    pm_counts = Counter(item["expected_source_doc"] for item in v4_items)
    print(f"\nDistinct postmortems covered: {len(pm_counts)} / 22")
    for title, count in sorted(pm_counts.items(), key=lambda x: (-x[1], x[0])):
        print(f"  {title.ljust(48)}: {count}")

    # 4. Counts per service
    svc_counts = Counter(item["service"] for item in v4_items)
    print(f"\nDistinct services covered: {len(svc_counts)} / 6")
    for svc, count in sorted(svc_counts.items(), key=lambda x: (-x[1], x[0])):
        print(f"  {svc.ljust(25)}: {count}")

    # 5. Counts per tier
    tier_counts = Counter(item["difficulty"] for item in v4_items)
    print(f"\nCounts per difficulty tier:")
    for tier, count in sorted(tier_counts.items(), key=lambda x: (-x[1], x[0])):
        print(f"  {tier.ljust(15)}: {count}")

    # 6. Overlap with previous eval sets
    prior_queries = []
    prior_files = [
        ("data/eval_set.json", "eval_set"),
        ("data/eval_set_fresh_v2.json", "fresh_v2"),
        ("data/eval_set_blind_v3.json", "blind_v3"),
    ]

    for pfile, label in prior_files:
        with open(pfile, "r", encoding="utf-8") as pf:
            data = json.load(pf)
        for item in data:
            prior_queries.append({
                "source": label,
                "id": item["id"],
                "query": item["query"],
                "tokens": tokenize(item["query"]),
            })

    print(f"\nTotal prior queries compared against: {len(prior_queries)} (eval_set: 35, fresh_v2: 10, blind_v3: 10)")

    pair_similarities = []
    high_overlap_count = 0

    for v4 in v4_items:
        v4_toks = tokenize(v4["query"])
        best_sim = 0.0
        best_match = None

        for pq in prior_queries:
            sim = jaccard(v4_toks, pq["tokens"])
            if sim > best_sim:
                best_sim = sim
                best_match = pq

        pair_similarities.append({
            "v4_id": v4["id"],
            "v4_query": v4["query"],
            "prior_source": best_match["source"] if best_match else "none",
            "prior_id": best_match["id"] if best_match else "none",
            "prior_query": best_match["query"] if best_match else "none",
            "jaccard": best_sim,
        })
        if best_sim > 0.5:
            high_overlap_count += 1

    pair_similarities.sort(key=lambda x: x["jaccard"], reverse=True)

    print(f"\nCount of v4 queries with token-Jaccard > 0.5 against any prior query: {high_overlap_count}")
    print("\nTop 5 highest token-Jaccard pairs against prior eval sets:")
    for i, p in enumerate(pair_similarities[:5], 1):
        print(f"  {i}. Jaccard = {p['jaccard']:.3f}")
        print(f"     v4 [{p['v4_id']}]: \"{p['v4_query']}\"")
        print(f"     prior [{p['prior_source']} / {p['prior_id']}]: \"{p['prior_query']}\"\n")


if __name__ == "__main__":
    main()
