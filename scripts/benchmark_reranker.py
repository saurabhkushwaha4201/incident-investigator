"""
scripts/benchmark_reranker.py — Cross-encoder latency at worst-case pool size.

Purpose:
  Measures how long cross-encoder reranking takes at pool-size 40 — the worst
  case when BM25 and vector search return entirely disjoint top-20 lists.
  This number gates Phase 3's agentic-retry loop: if total POST /query latency
  is already near the demo budget, multiple retrieval calls per agentic turn
  may not be viable.

Output:
  - Reranker-only latency (ms) at pool-size 40
  - Estimated total POST /query latency (midpoint Phase 1 baseline + reranker)

Run from project root:
    python scripts/benchmark_reranker.py
"""
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.reranker import rerank

# Synthetic pool of 40 chunks — worst-case candidate count
# (union of two top-20 lists with zero overlap).
# Chunk texts are 200-char padding to simulate realistic postmortem prose size.
QUERY = "billing service charges customers twice during Redis connection pool exhaustion"
CANDIDATES = [
    {
        "chunk_id":    str(i),
        "incident_id": str(i % 5),  # 5 incidents, multiple chunks each
        "chunk_text":  (
            f"Chunk {i}: Redis connection pool exhausted during traffic spike. "
            f"Rate limiter failed open. Idempotency key lookup returned miss. "
            f"Duplicate webhook processed. " * 3
        )[:200],
        "chunk_index": i,
    }
    for i in range(40)
]

N_RUNS = 10

print("Benchmarking cross-encoder reranker at pool-size 40...")
print(f"Model: cross-encoder/ms-marco-MiniLM-L-6-v2")
print(f"Runs: {N_RUNS} (warm-up excluded)\n")

# Warm-up: model init + JIT cost excluded from measurement
print("Warm-up pass (not measured)...")
rerank(QUERY, CANDIDATES[:5], top_k=5)
print("Warm-up complete.\n")

# Timed runs
start = time.perf_counter()
for _ in range(N_RUNS):
    rerank(QUERY, CANDIDATES, top_k=5)
elapsed_ms = (time.perf_counter() - start) / N_RUNS * 1000

print(f"Results:")
print(f"  Reranker-only latency at pool-size 40: {elapsed_ms:.1f}ms (avg over {N_RUNS} runs)")
print(f"  Candidate pool:                        40 chunks, 200-char synthetic text each")
print(f"  NOTE: Real pipeline latency will differ — real postmortem chunks are longer,")
print(f"        and cross-encoder cost scales with (query_len + chunk_text_len).")
print()
print("Interpretation:")
if elapsed_ms < 200:
    print(f"  Synthetic benchmark: {elapsed_ms:.0f}ms — within 200ms threshold.")
    print(f"  Real pipeline latency may be higher if chunk texts are longer than 200 chars.")
elif elapsed_ms < 500:
    print(f"  Synthetic benchmark: {elapsed_ms:.0f}ms — borderline.")
    print(f"  Run run_eval_phase2.py for real pipeline latency with actual chunk lengths.")
else:
    print(f"  Synthetic benchmark: {elapsed_ms:.0f}ms — exceeds 500ms on synthetic 200-char input.")
    print(f"  Real pipeline latency will be higher. Run run_eval_phase2.py to measure.")
