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

# Phase 1 POST /query baseline midpoint
PHASE1_BASELINE_MS = 1750

print(f"Results:")
print(f"  Reranker latency at pool-size 40: {elapsed_ms:.1f}ms (avg over {N_RUNS} runs)")
print(f"  Phase 1 POST /query baseline:     ~1400–2100ms (~{PHASE1_BASELINE_MS}ms midpoint)")
print(f"  Estimated Phase 2 POST /query:    ~{PHASE1_BASELINE_MS + elapsed_ms:.0f}ms")
print()
print("Interpretation:")
if elapsed_ms < 200:
    print(f"  ✓ {elapsed_ms:.0f}ms is within Phase 3 agentic-retry budget.")
    print(f"    Two retrieval calls per agentic turn ≈ {2 * (PHASE1_BASELINE_MS + elapsed_ms):.0f}ms — demo-viable.")
elif elapsed_ms < 500:
    print(f"  ~ {elapsed_ms:.0f}ms is borderline. Phase 3 agentic loops with multiple")
    print(f"    retrieval calls may push total latency past demo-viable limits.")
    print(f"    Measure total POST /query latency (including LLM) before deciding.")
else:
    print(f"  ✗ {elapsed_ms:.0f}ms exceeds 500ms. Report honestly in Phase 2 findings.")
    print(f"    Phase 3's agentic retry loop should be designed around this constraint.")
