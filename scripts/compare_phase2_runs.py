"""
scripts/compare_phase2_runs.py — Compare results/phase2_baseline.jsonl vs results/phase2_candidate_a.jsonl.

Identifies all queries where rank changed (improvements vs. worsenings)
and checks per-set Top-1 / Top-5 counts and protected baseline hits.
"""
import json


def load_rows(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def effective_rank(rank: int) -> int:
    return 999 if rank == -1 else rank


def main():
    base_rows = load_rows("results/phase2_baseline.jsonl")
    cand_rows = load_rows("results/phase2_candidate_a.jsonl")

    base_map = {(r["set"], r["id"]): r for r in base_rows}
    cand_map = {(r["set"], r["id"]): r for r in cand_rows}

    improvements = []
    worsenings = []

    for key, b in base_map.items():
        c = cand_map[key]
        br = b["rank"]
        cr = c["rank"]
        if br == cr:
            continue
        eb = effective_rank(br)
        ec = effective_rank(cr)
        entry = (key[0], key[1], br, cr)
        if ec < eb:
            improvements.append(entry)
        else:
            worsenings.append(entry)

    print("=" * 70)
    print("PHASE 2 COMPARISON: BASELINE vs CANDIDATE A")
    print("=" * 70)
    print(f"Total queries compared: {len(base_map)}")

    print(f"\nRank Improvements ({len(improvements)} queries):")
    for s, qid, br, cr in improvements:
        print(f"  {s.ljust(10)} | {qid.ljust(8)} | rank {br:2d} -> {cr:2d}")

    print(f"\nRank Worsenings ({len(worsenings)} queries):")
    for s, qid, br, cr in worsenings:
        print(f"  {s.ljust(10)} | {qid.ljust(8)} | rank {br:2d} -> {cr:2d}")

    top1_regressions = [
        (key[0], key[1], b["rank"], cand_map[key]["rank"])
        for key, b in base_map.items()
        if b["top1"] and not cand_map[key]["top1"]
    ]
    top5_regressions = [
        (key[0], key[1], b["rank"], cand_map[key]["rank"])
        for key, b in base_map.items()
        if b["top5"] and not cand_map[key]["top5"]
    ]
    print(f"\nTop-1 Regressions: {len(top1_regressions)}")
    print(f"Top-5 Regressions: {len(top5_regressions)}")


if __name__ == "__main__":
    main()
