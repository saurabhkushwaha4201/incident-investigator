# Phase 2 — Interview Deep Dive

> This document is the interview preparation reference for Phase 2. It covers the
> architecture decisions, what worked, what failed, and the honest trade-offs. Every
> number here traces back to a real run output documented in phase2_eval_findings.md.

---

## The One-Paragraph Opening Answer

"Phase 2 added three layers on top of Phase 1''s simple vector retrieval: header-based
chunking to make chunks semantically coherent, BM25 hybrid retrieval to catch exact
keyword matches that vector search misses, and a cross-encoder reranker that reads
each query-chunk pair together rather than comparing pre-computed vectors. The result
was a 17-point jump in Top-1 accuracy (60% to 76.7%) and a 50-point jump in
paraphrased Top-1 (12.5% to 62.5%). The cost was a 7-point Top-5 recall drop traced
to chunking boundary decisions, and significantly higher latency from the reranker.
Every failure mode is diagnosed with a confirmed root cause."

---

## Q&A Bank — Likely Interview Questions

---

### "Walk me through the Phase 2 architecture."

**Answer:**

Phase 1 was a single-pass pipeline: embed the query, find the 5 most similar chunks by
cosine similarity, pass them to the LLM. No ranking logic, no keyword matching.

Phase 2 added three layers:

1. **Header-based chunking (at ingestion):** Instead of splitting postmortems at
   paragraph breaks, split at Markdown section headers (## Summary, ## Root Cause,
   etc.). Each chunk becomes one complete, semantically coherent section — ~9-12 chunks
   per document instead of 2-4 paragraphs.

2. **Hybrid retrieval (at query time):** Run two searches in parallel — vector search
   (top-20) and BM25 keyword search (top-20). Union them into a candidate pool of up
   to 40 chunks. Apply a cap of 3 chunks per incident upstream to prevent one incident
   from monopolising the pool.

3. **Cross-encoder reranker:** Feed every (query, candidate chunk) pair to a
   cross-encoder model that reads both together and outputs a relevance score. This is
   fundamentally different from bi-encoder retrieval — it sees the relationship between
   query and text, not just their independent vectors. Reranked output has a cap of 2
   chunks per incident to prevent monopoly in the final top-5.

---

### "Why did you add BM25? Vector search wasn't enough?"

**Answer:**

Vector search is good at semantic similarity but misses exact keyword matches. If a
postmortem mentions "Redis connection pool exhaustion" and the query uses those exact
words, BM25 finds it with higher precision than a vector model that might map those
words to a broad "database failure" concept.

The honest finding from my evaluation was more nuanced: BM25 hybrid retrieval on its
own actually hurt Top-5 accuracy (86.7% -> 80.0%). I diagnosed two causes:

- **RRF dilution (cost: 1 query):** For jargon-heavy technical queries, BM25 latches
  onto the wrong keywords. Averaging it in via RRF pulls down documents that the vector
  model ranked correctly.
- **Diversity cap exclusion (cost: 1 query):** The cap=3 upstream filter occasionally
  removes a correct chunk that happened to be the 4th or 5th hit from the same incident.

BM25 hybrid retrieval only improved accuracy when combined with the cross-encoder
reranker (Run C). The reranker was able to rescue correctly-matching documents from the
noisier hybrid pool. So the correct framing is: BM25 adds candidate diversity, the
reranker provides the ranking signal — neither is useful without the other.

---

### "What is a cross-encoder and why is it better than bi-encoder retrieval?"

**Answer:**

A **bi-encoder** (what Phase 1 used) embeds the query and each document chunk
separately, then compares their vectors with cosine similarity. It''s fast because
embeddings are precomputed, but it forces the model to represent each text independently
without seeing the other.

A **cross-encoder** takes the query and a document chunk as a *pair* and reads them
together as a single sequence. It directly models the relationship between them and
outputs a single relevance score. It cannot be precomputed because the score depends on
the query, so it must run at query time for each candidate.

The trade-off: cross-encoders are 10-100x slower but far more accurate at ranking.
That is why you use them in a two-stage setup — bi-encoder retrieves candidates fast,
cross-encoder reranks a small candidate pool precisely. My pipeline retrieves ~40
candidates and reranks all of them.

---

### "What went wrong in Phase 2? What are its limitations?"

**Answer (structured, not defensive):**

Three categories of failure, each with a confirmed root cause:

**1. Chunking regression (eval_014, eval_028):**
Header-based chunking split "symptom text" and "mechanism text" into separate sections.
For example, a query about "latency spike with no errors" best matches a chunk that
says "backpressure caused latency spikes" — but the Root Cause chunk that actually
explains the mechanism says "blocking log writes, thread starvation." These are in
separate chunks under header-based splitting. The correct chunk dropped from rank ~3
(Phase 1) to rank 6-11 (Phase 2) in raw vector retrieval, below the reranker''s
candidate pool. Confirmed by a stage-by-stage tracing script.

**2. Vocabulary gap (eval_022):**
A user asking about "old account states" and a document describing "read replica lag"
do not share vocabulary. No retrieval tuning bridges this — the embedding model has no
reason to place these near each other in vector space. This query failed in Phase 1 and
still fails in Phase 2. Fix requires LLM query rewriting before retrieval — Phase 3.

**3. Latency:**
The cross-encoder added ~2100ms to retrieval (excluding LLM). The synthetic benchmark
at 200-char chunks measured ~529ms; real postmortem chunks average 336 chars, scaling
predicts ~888ms, but actual is ~2126ms — ~1238ms unexplained. Chunk length is a
confirmed contributing factor (every query with a max chunk ≥600 chars exceeded 2000ms
in one instrumented run), but not the full explanation. The unexplained residual is an
honest open item, not a false claim of resolution.

---

### "Top-5 went down from Phase 1. Isn't that a regression?"

**Answer:**

It is a deliberate trade-off, not an accidental regression, and I can trace exactly why
it happened.

Phase 1 had 96-97% Top-5 accuracy with ~2-4 paragraph chunks per document. Phase 2''s
header-based chunking produces 9-12 section chunks per document — more chunks per
document means more chances for irrelevant chunks to crowd the top-20 retrieval pool.
Two specific queries (eval_014, eval_028) lost their Top-5 hit because the relevant
text was split across chunk boundaries in a way that weakened the vector signal.

But the important framing is: in a RAG system, the LLM reads the top result first and
anchors its answer on it. A 60% Top-1 means 40% of the time the LLM''s primary context
is the wrong incident — that is far more damaging than losing 2 queries from Top-5.

Phase 2 moved Top-1 from 60% to 76.7% and Paraphrased Top-1 from 12.5% to 62.5%. The
system went from "sometimes useful" to "reliably precise." The Top-5 cost is real and
honest — the net result is a better system for the use case.

---

### "How did you measure and validate your results?"

**Answer:**

I built a dedicated evaluation script (run_eval_phase2.py) that:
- Runs all 30 scored queries (22 clear-tier + 8 paraphrased-tier) through the full pipeline
- Reports Top-5 and Top-1 accuracy separately per tier and overall
- Records per-query latency (mean and max)
- Lists misses with the actual top-5 titles retrieved

I ran three configurations independently:
- **Run A** (chunking only, no BM25, no reranker): reproduced Phase 1''s vector search
  over the new chunks to isolate the chunking layer''s effect
- **Run B** (--no-rerank flag): BM25 + RRF, no reranker, to isolate BM25''s contribution
- **Run C** (full pipeline): hybrid + reranker, the final system

Run C was repeated 3 times to confirm stability. Accuracy was identical every time
(27/30, 23/30). Latency varied run-to-run (~240ms swing on the mean), so latency
numbers are reported as ranges.

For specific failure modes, I wrote targeted diagnostic scripts:
- trace_eval_misses.py: followed eval_014 and eval_028 through every pipeline stage
  to identify exactly where they dropped out
- check_run_b.py: ran a fully uncapped baseline to attribute the Run B accuracy drop to
  RRF dilution vs. the diversity cap separately
- verify_named_queries.py: confirmed exact ranks for the 6 queries representing the
  primary Phase 1 failure modes

---

### "What would you do differently if you built Phase 2 again?"

**Answer:**

Two things, both about process rather than architecture:

**1. Measure before building, not after.**
All three Phase 2 components — chunking, BM25, reranker — were built in one commit.
Run A, B, C were reconstructed after the fact. This is directly why the chunking
regression (96-97% -> 86.7%) went undetected until the full measurement pass. If I
had measured Run A (chunking only) before writing the BM25 code, I would have caught
the regression immediately and fixed the chunk boundary issue before adding more
complexity on top of it.

**2. Synthetic benchmarks are not the same as real corpus measurements.**
I benchmarked the reranker at 200-char synthetic chunks and got ~529ms. Real chunks
average 336 chars and produce ~2126ms — a 4x gap. The latency planning assumption was
wrong and the error compounded into the Phase 3 design. The fix is to measure against
the actual corpus, not a synthetic approximation, before committing to latency budgets.

---

### "Why do you need Phase 3? Isn''t Phase 2 good enough?"

**Answer:**

Phase 2 is good enough for the queries where vocabulary already overlaps between the
user and the document. It is not good enough for the remaining failures, and those
failures are structurally unaddressable by retrieval.

Three specific reasons Phase 3 is needed:

1. **eval_022 (vocabulary gap):** The user says "old account states," the document says
   "read replica lag." Vector search, BM25, and the reranker all need some overlap to
   work. When there is zero overlap, nothing in Phase 2 can surface the right document.
   The only fix is to translate the user''s vocabulary into technical terms before
   retrieval runs. That translation requires an LLM making a judgment call — it is
   an agentic decision, not a retrieval operation.

2. **eval_014, eval_028 (rank 6-11):** The correct document exists in the index and is
   findable. The problem is "didn''t look from the right angle the first time." A second
   retrieval attempt with a differently-phrased query would likely recover these. But
   something has to decide whether a second attempt is warranted — Phase 2 has no
   mechanism to assess whether its own output is good.

3. **5 insufficient-evidence queries:** Cosine similarity always returns something.
   Phase 2 confidently returns 5 chunks even when none of them are relevant — there is
   no concept of abstaining. For incident investigation, a confident wrong answer is
   worse than "I don''t know" because it sends an engineer down the wrong path.

Phase 3 is specifically about closing these three gaps. It is not additional complexity
for its own sake.

---

## Numbers to Memorise

| Metric | Phase 1 | Phase 2 | Delta |
|---|---|---|---|
| Top-5 | 96-97% | 90.0% | -7 points |
| Top-1 | 60.0% | 76.7% | +16.7 points |
| Paraphrased Top-1 | 12.5% | 62.5% | +50 points |
| Retrieval latency | ~1750ms (total, incl. LLM) | ~2126ms (retrieval only, excl. LLM) | ~2x slower |
| Run B vs Run A Top-5 | — | 86.7% -> 80.0% (-6.7) | BM25 alone hurts |
| Benchmark reranker | — | ~529ms (200-char synthetic) | Understimates real cost |
| Real reranker | — | ~2126ms (336-char real chunks) | 4x benchmark |
| Unexplained latency residual | — | ~1238ms | Open |

---

## Three Things That Must Not Be Claimed

1. **"Hybrid retrieval improved things"** — BM25 standalone hurt Top-5 by 6.7 points.
   It only helps in combination with the reranker. The correct claim is "the combined
   pipeline (BM25 + reranker) improved things."

2. **"Phase 1 Top-5 was 97%"** — it was 96-97% (29-30/30). It varied run to run due to
   nondeterminism in the vector search. Phase 2 Run C is stable at exactly 90.0%.

3. **"The latency gap is explained"** — ~888ms is explained by chunk length scaling.
   ~1238ms remains unexplained. The honest statement is "chunk length is a confirmed
   contributing factor, but not the full explanation."

---

## Script Reference (What Each Script Does)

| Script | Purpose | Status |
|---|---|---|
| run_eval.py | Phase 1 baseline evaluation | Permanent — used to confirm Phase 1 numbers |
| run_eval_phase2.py | Phase 2 full eval (Run B with --no-rerank, Run C default) | Permanent — primary eval tool |
| benchmark_reranker.py | Measures cross-encoder latency at pool-40 with synthetic chunks | Permanent — latency reference |
| seed_incidents.py | Seeds the database from postmortem markdown files | Permanent — required for setup |
| verify_named_queries.py | Confirms exact ranks for 6 key failure-mode queries | Permanent — targeted regression check |
| check_run_b.py | Isolated the RRF dilution vs. cap=3 contribution to Run B drop | Diagnostic — keep for attribution evidence |
| check_eval_001_chunks.py | Traced the eval_001 unit test vs. pipeline contradiction | Diagnostic — keep for attribution evidence |
| trace_eval_misses.py | Stage-by-stage trace for eval_014 and eval_028 | Diagnostic — keep for attribution evidence |
