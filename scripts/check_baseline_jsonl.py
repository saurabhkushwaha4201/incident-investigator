"""
scripts/check_baseline_jsonl.py — Verification of results/phase2_baseline.jsonl.
Counts rows with rank==1 (Top-1) and rank in [1..5] (Top-5) per set,
and lists exact query IDs for hits and misses.
"""
import json
from collections import defaultdict


def main():
    by_set = defaultdict(list)
    with open("results/phase2_baseline.jsonl", "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            row = json.loads(line)
            by_set[row["set"]].append(row)

    print("=" * 80)
    print("ZERO-API CHECK FROM results/phase2_baseline.jsonl")
    print("=" * 80)

    for s, rows in by_set.items():
        total = len(rows)
        top1_hits = [r["id"] for r in rows if r["rank"] == 1]
        top1_misses = [f"{r['id']} (rank {r['rank']})" for r in rows if r["rank"] != 1]
        top5_hits = [r["id"] for r in rows if 1 <= r["rank"] <= 5]
        top5_misses = [f"{r['id']} (rank {r['rank']})" for r in rows if not (1 <= r["rank"] <= 5)]

        print(f"\nSet: {s} (n={total})")
        print(f"  Top-1: {len(top1_hits)}/{total}")
        print(f"  Top-5: {len(top5_hits)}/{total}")
        print(f"  Top-1 Hits:   {top1_hits}")
        print(f"  Top-1 Misses: {top1_misses}")
        print(f"  Top-5 Misses: {top5_misses}")


if __name__ == "__main__":
    main()
