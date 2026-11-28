"""
scripts/summarize_ragas.py — Deterministic summarizer for results/ragas_full.jsonl.

Reads results/ragas_full.jsonl only (zero API calls) and prints:
  - Per-query table: id, terminal_state, confidence, top1_match, 4 metric scores
    (null as "null (<ErrorType>)"), pipeline tokens, judge tokens
  - Token totals (Key A eval_001..006, Key B eval_007..012, and combined 12)
  - Count of rows per terminal_state
  - Null count per metric split into rate_limit vs other
  - eval_001 raw_answer and terminal_state from the full run
"""
import json
from collections import Counter


METRICS = ["context_precision", "context_recall", "faithfulness", "answer_relevancy"]


def classify_error(err: str | None) -> tuple[str, str]:
    if not err:
        return "None", "none"
    err_type = err.split(":", 1)[0].strip()
    if "RateLimitError" in err_type or "429" in err or "rate_limit" in err.lower():
        return err_type, "rate_limit"
    return err_type, "other"


def fmt_metric(metric_dict: dict) -> str:
    score = metric_dict.get("score")
    if score is None:
        err_type, _ = classify_error(metric_dict.get("error"))
        return f"null ({err_type})"
    return f"{score:.4f}"


def main() -> None:
    with open("results/ragas_full.jsonl", "r", encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]

    print("=" * 115)
    print(f"RAGAS FULL RUN SUMMARY (rows={len(rows)})")
    print("=" * 115)

    header = (
        f"{'ID':<9} | {'Terminal State':<20} | {'Conf':<6} | {'Top1':<5} | "
        f"{'CtxPrec':<10} | {'CtxRec':<10} | {'Faithful':<18} | {'AnsRelev':<24} | "
        f"{'PipeTok':>7} | {'JudgeTok':>8}"
    )
    print(header)
    print("-" * len(header))

    state_counts: Counter[str] = Counter()
    null_splits = {m: {"rate_limit": 0, "other": 0} for m in METRICS}

    for r in rows:
        m = r["metrics"]
        state_counts[r["terminal_state"]] += 1
        for metric_name in METRICS:
            if m[metric_name]["score"] is None:
                _, bucket = classify_error(m[metric_name].get("error"))
                null_splits[metric_name][bucket] += 1

        print(
            f"{r['id']:<9} | {r['terminal_state']:<20} | {str(r.get('confidence', '')):<6} | "
            f"{r['top1_match']:<5} | {fmt_metric(m['context_precision']):<10} | "
            f"{fmt_metric(m['context_recall']):<10} | {fmt_metric(m['faithfulness']):<18} | "
            f"{fmt_metric(m['answer_relevancy']):<24} | "
            f"{r['pipeline_tokens']['total_tokens']:>7} | {r['judge_tokens']['total_tokens']:>8}"
        )

    key_a_ids = {f"eval_{i:03d}" for i in range(1, 7)}
    key_b_ids = {f"eval_{i:03d}" for i in range(7, 13)}

    def sum_tokens(subset: list[dict]) -> tuple[int, int, int]:
        pt = sum(r["pipeline_tokens"]["total_tokens"] for r in subset)
        jt = sum(r["judge_tokens"]["total_tokens"] for r in subset)
        return pt, jt, pt + jt

    pt_a, jt_a, tot_a = sum_tokens([r for r in rows if r["id"] in key_a_ids])
    pt_b, jt_b, tot_b = sum_tokens([r for r in rows if r["id"] in key_b_ids])
    pt_all, jt_all, tot_all = sum_tokens(rows)

    print("\n--- Token Totals ---")
    print(f"Key A (eval_001..006): pipeline={pt_a}, judge={jt_a}, combined={tot_a}")
    print(f"Key B (eval_007..012): pipeline={pt_b}, judge={jt_b}, combined={tot_b}")
    print(f"Total (12 queries):    pipeline={pt_all}, judge={jt_all}, combined={tot_all}")

    print("\n--- Count of Rows per terminal_state ---")
    for st, cnt in sorted(state_counts.items()):
        print(f"  {st}: {cnt}")

    print("\n--- Null Count per Metric (rate_limit vs other) ---")
    total_nulls = 0
    total_rl = 0
    total_other = 0
    for metric_name in METRICS:
        rl = null_splits[metric_name]["rate_limit"]
        ot = null_splits[metric_name]["other"]
        total_rl += rl
        total_other += ot
        total_nulls += rl + ot
        print(f"  {metric_name:<20}: total_null={rl + ot}/{len(rows)} (rate_limit={rl}, other={ot})")
    print(f"  TOTAL NULLS         : {total_nulls}/{len(rows) * len(METRICS)} (rate_limit={total_rl}, other={total_other})")

    eval_001 = next(r for r in rows if r["id"] == "eval_001")
    print("\n--- eval_001 Full Run Record ---")
    print(f"terminal_state: {eval_001['terminal_state']}")
    print(f"confidence:     {eval_001['confidence']}")
    print(f"abstained:      {eval_001['abstained']}")
    print(f"raw_answer_equals_answer: {eval_001['raw_answer'] == eval_001['answer']}")
    print("raw_answer:")
    print(eval_001["raw_answer"])


if __name__ == "__main__":
    main()
