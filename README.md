# 🔍 incident-investigator

[![CI Pipeline](https://github.com/saurabhkushwaha4201/incident-investigator/actions/workflows/ci.yml/badge.svg)](https://github.com/saurabhkushwaha4201/incident-investigator/actions/workflows/ci.yml)
[![Python: CI 3.11; fresh-clone tests run on 3.14.6; RAGAS venv 3.11](https://img.shields.io/badge/Python-CI_3.11%3B_fresh--clone_3.14.6%3B_RAGAS_3.11-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-005571?style=flat&logo=fastapi)](https://fastapi.tiangolo.com/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-316192?style=flat&logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> **Semantic search + reasoning over an engineering team's incident history.**  
> Retrieves relevant past postmortems for an incident description and proposes a root cause with citations. Designed to abstain when evidence is insufficient; measured behavior and limitations are in [Known Issues](#known-issues).

---

## ⚡ The Problem

When production incidents happen, on-call engineers search their team's postmortem history for similar past incidents. Existing tools fail at this:

- **Keyword search** misses paraphrased problems ("charged twice" ≠ "duplicate webhook processing")  
- **Tribal knowledge** doesn't scale and breaks when people leave
- **Dashboards** show *that* something broke, not *why*

This project builds a semantic layer over an org's incident knowledge base — ingesting postmortems and synthetic logs, answering natural-language queries with grounded root-cause analysis and citations.

---

## 🚀 Quick Start

```bash
# 1. Start Postgres + pgvector
docker-compose up -d

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment
cp .env.example .env
# Add your GROQ_API_KEY to .env

# 4. Start the app
uvicorn main:app --reload

# 5. Seed the corpus (first time only)
python scripts/seed_incidents.py

# 6. Run tests
pytest tests/test_phase1.py -v
```

*Fresh-clone verification note:* Dependency installation (`pip install -r requirements.txt`) and `python -m pytest -q` passed (`60 passed, 1 xfailed`) in a fresh clone against the local running Postgres container and cached HuggingFace models; steps 1, 4, and 5 (clean Postgres volume bring-up, live `uvicorn` queries, and `scripts/seed_incidents.py` ingestion) are not verified from a fresh clone.

---

## 🛠️ How This Was Built

Implementation and evaluation scripts were built with an AI coding agent working under written rules: raw command-and-output reporting only, pre-registered pass/fail criteria before runs, and no re-runs on failed gates. Generated outputs and metrics were verified by the author against repository files and committed `.jsonl` logs.

---

## 🌐 API Usage

### 1. Ingest an incident
```http
POST /incidents
Content-Type: application/json

{
  "title": "Billing double-charge — Redis fail-open",
  "postmortem_body": "## Root Cause\nRedis became unreachable...",
  "service_tags": ["api_gateway", "redis", "billing_service"],
  "timeline": [
    {"time": "2026-07-15T14:30:00Z", "event": "Redis connection pool exhausted"},
    {"time": "2026-07-15T14:32:00Z", "event": "Rate limiter failed open"}
  ]
}
```
**What happens:** the endpoint atomically chunks + embeds the postmortem body, generates 20-80 synthetic log rows per timeline event (clustered ±30s), and commits everything in a single transaction.

### 2. Query the system
```http
POST /query
Content-Type: application/json

{"query": "Users are reporting they were charged twice for the same order", "k": 5}
```
**Response:**
```json
{
  "answer": "Based on incident [incident: abc-123], the root cause was Redis becoming unreachable...",
  "cited_incidents": ["abc-123"]
}
```

---

## 🏗️ Architecture

```text
POST /incidents
    │
    ├─ chunk_text()     RecursiveCharacterTextSplitter (paragraph-first)
    ├─ embed_texts()    all-MiniLM-L6-v2, 384-dim, local (no API call)
    ├─ INSERT chunks    pgvector Vector(384) column
    └─ INSERT logs      20-80 ERROR/WARN rows per timeline event + INFO noise

POST /query
    │
    ├─ embed_texts([query])
    ├─ cosine_distance() top-k over chunks table (exact scan, no ivfflat index)
    └─ Groq openai/gpt-oss-20b → answer with citations (Phase 1 baseline; Phase 2+ adds BM25 + Candidate A reranking + LangGraph loop)
```

**Key design decisions:**
- **Logs are never embedded** — stored as structured SQL rows, queried with filters (Phase 2+)
- **Ingestion is atomic** — postmortem + chunks + logs committed in one transaction
- **No ivfflat index** — exact sequential scan at this corpus size (~200 chunks) is 1-5ms and correct
- **One ingestion code path** — `POST /incidents` is used by the seed script, live demo additions, and future UI

---

## 📂 Project Structure

```text
├── main.py                    FastAPI app, router registration, create_all()
├── routers/
│   ├── incidents.py           POST /incidents
│   └── query.py               POST /query
├── services/
│   ├── embedder.py            Chunking + local embedding
│   ├── ingestion.py           create_incident() — atomic write
│   ├── retrieval.py           retrieve_top_k() — cosine similarity
│   └── llm.py                 Groq/OpenAI/Gemini provider interface
├── models/
│   ├── db_models.py           SQLAlchemy: Incident, Chunk, LogEntry
│   └── schemas.py             Pydantic request/response shapes
├── db/
│   ├── database.py            Engine + get_db() dependency
│   └── init.sql               CREATE EXTENSION vector (runs once)
├── data/
│   ├── postmortems/           22 .md + .json pairs
│   └── eval_set.json          35 eval entries (clear / paraphrased / insufficient_evidence)
├── docs/
│   ├── README.md                    Index of kept docs, pre-registrations, and findings
│   ├── architecture.md              Canonical Tollgate service names + constraints
│   ├── postmortem_template.md       Exact section headers required by Phase 2 chunker
│   ├── phase1_eval_findings.md      Phase 1 baseline retrieval eval results
│   ├── phase2_eval_findings.md      Phase 2 baseline & hybrid/rerank findings
│   ├── phase2_improvement_rules.md  Phase 2 Candidate A pre-registration & results
│   ├── phase3_eval_findings.md      Phase 3 agentic routing & confidence findings
│   ├── phase3b_generation_rules.md  Phase 3b generation & citation pre-registration/results
│   ├── ragas_rules.md               Phase 4 RAGAS pre-registration & per-query results
│   └── resume_claims.md             Condensed claims linked to committed files
├── results/
│   └── README.md                    Index & script provenance of committed JSONL results
├── scripts/
│   ├── seed_incidents.py            Calls create_incident() for all 22 postmortems
│   ├── run_retrieval_eval.py        Evaluates Phase 2 baseline & Candidate A retrieval
│   ├── run_ragas.py                 Evaluates RAGAS metrics in .venv-ragas
│   ├── check_links.py               Validates local markdown links and heading anchors
│   └── manual/test_graph_retry.py   Manual import-time LangGraph retry script (excluded by pytest)
└── tests/
    └── ...                          Pytest suite (60 passed, 1 xfailed; CI runs test_phase1.py)
```

---

## 📚 Corpus

**22 postmortems** covering realistic failure modes in a fictional SaaS org (Tollgate). *(21 of the 22 `.json` files inline `postmortem_body` byte-identical to their `.md` counterparts; `redis-fail-open-double-charge.json` omits the inline body and `scripts/seed_incidents.py` loads it from `redis-fail-open-double-charge.md`.)*

| Category | Examples |
|---|---|
| 🔴 **Redis** | Fail-open double-charge, circuit breaker flapping, async queue eviction |
| 🟡 **Auth** | Refresh token replay, JWT clock skew, rolling deploy key mismatch |
| 🟢 **Billing** | HMAC mismatch silent drop, idempotent upsert race, idempotency window |
| 🔵 **Infra** | Postgres pool exhaustion, thundering herd, DNS TTL stale, TLS cert expiry |
| 🟣 **API** | Rate limiter + retry storm, route regex 404, log sink backpressure |

**Eval set (35 entries, 3 tiers):**
- `clear` (22) — direct retrieval
- `paraphrased` (8) — query uses different words than the postmortem
- `insufficient_evidence` (5) — system should refuse to answer

---

## 🛠️ Tech Stack

| Layer | Technology | Notes |
|---|---|---|
| **API** | FastAPI | Async, type-safe, SSE streaming (`/api/investigate/stream`) |
| **DB + Vector** | PostgreSQL + pgvector | Free, self-hosted, exact cosine at this scale |
| **Embeddings** | all-MiniLM-L6-v2 (local) | Free, no API call, used for both retrieval and RAGAS embeddings |
| **LLM (runtime)** | Groq `openai/gpt-oss-20b` | Free tier, `temperature=0.0` in `generate_node` |
| **LLM (RAGAS judge)**| Groq `openai/gpt-oss-20b` | `temperature=0.0`, `max_tokens=4096`, runs in `.venv-ragas` (Python 3.11; [`requirements-ragas.txt`](requirements-ragas.txt)); same model as generator |
| **Schema** | SQLAlchemy ORM (`<2.1` pinned in `requirements.txt` and `.venv-ragas`) | Single source of truth (no DDL drift vs. Python models) |
| **Infrastructure** | Docker Compose | One-command Postgres + pgvector setup |

---

## 🗺️ Phase Roadmap

| Phase | Status | What it adds |
|---|---|---|
| **0 — Data + Infrastructure** | ✅ Complete | Docker, FastAPI, 22 postmortems, eval set |
| **1 — Naive RAG** | ✅ Complete | Chunking, embedding, cosine retrieval, generation |
| **2 — Advanced RAG** | ✅ Complete | Header chunking, BM25 hybrid, cross-encoder rerank + Candidate A (title prefix). See [`docs/phase2_improvement_rules.md`](docs/phase2_improvement_rules.md). |
| **3 — Agentic RAG** | ✅ Complete (baseline retrieval) | LangGraph router, precheck triage, confidence gate, abstention, citation validator (`Phase 3b`). See [`docs/phase3_eval_findings.md`](docs/phase3_eval_findings.md). |
| **3.5 — SSE Backend** | ✅ Backend Complete / Frontend Skipped | FastAPI SSE endpoint (`POST /api/investigate/stream`), `classify_terminal`, stubbed endpoint tests (SSE endpoint commit, 2026-11-22); React frontend not built. |
| **4 — RAGAS Evaluation** | ✅ Complete | 12-query (`eval_001`–`eval_012`) evaluation on Candidate A + `retries=0` + `temperature=0.0` in `.venv-ragas`. See [`docs/ragas_rules.md`](docs/ragas_rules.md). |

---

## 📊 Evaluation Summary

### Phase 2 Retrieval: Baseline vs. Candidate A (`ENABLE_CANDIDATE_A=1`)
Candidate A prepends the incident title to the cross-encoder reranker input (`f"{incident_title}. {chunk_text}"`) with no changes to vector search, BM25, candidate pool construction, `cap=2`, or Top-5 truncation ([`scripts/run_retrieval_eval.py`](scripts/run_retrieval_eval.py), [`results/phase2_baseline.jsonl`](results/phase2_baseline.jsonl), [`results/phase2_candidate_a.jsonl`](results/phase2_candidate_a.jsonl)):

| Evaluation Set | Scored Queries | Baseline Top-1 | Candidate A Top-1 | Baseline Top-5 | Candidate A Top-5 | Notes |
|---|---|---|---|---|---|---|
| `data/eval_set.json` | 30 | 23 / 30 | **23 / 30** | 27 / 30 | **28 / 30** | `eval_014` `-1 → 3`; 0 Top-1 regressions |
| `data/eval_set_fresh_v2.json` | 8 | 5 / 8 | **5 / 8** | 8 / 8 | **8 / 8** | `F07` rank `3 → 4`; 0 Top-1 regressions |
| `data/eval_set_blind_v3.json` | 5 | 4 / 5 | **4 / 5** | 5 / 5 | **5 / 5** | 0 regressions |
| `data/eval_set_blind_v4.json` (all) | 37 | 21 / 37 | **26 / 37** | 34 / 37 | **34 / 37** | +5 Top-1 across 4 incidents (`V4-04, 14, 25, 31, 32`); `V4-11` `4 → 5` |
| `data/eval_set_blind_v4.json` (no overlap) | 33 | 18 / 33 | **23 / 33** | 30 / 33 | **30 / 33** | Excludes `V4-12, 23, 28, 37` |
| `data/eval_set_blind_v4.json` (per-incident) | 22 incidents | 10 / 22 | **13 / 22** | 19 / 22 | **19 / 22** | All queries for incident must hit |

- **Title-Visible Confound:** `data/eval_set_blind_v4.json` was drafted by the coding agent with all 22 incident titles visible, and Candidate A prepends the incident title to the cross-encoder input. Some of the +5 Top-1 gain on `blind_v4` may reflect queries echoing title concepts rather than pure generalization (`eval_set` Top-1 remained 23/30).

### Phase 3 & 3b Results *(All Measured on Baseline Retrieval, Prior to Candidate A)*
- **Runtime model:** `openai/gpt-oss-20b` via Groq, recorded on every row of all 10 committed Phase 3 and Phase 3b JSONL files ([`results/README.md`](results/README.md)). Earlier exploratory runs are not retained and not cited (their filenames suggested `llama3-8b`, with no model recorded per row).
- **Retries (`baseline retrieval`):** LLM query-rewrite retries gave no change in Top-1 on `eval_set.json` (23/30 with retries ON vs. 23/30 with retries OFF; 1 main run; 4 of 35 queries retried, 0 of 3 known misses recovered). `MAX_RETRIES_DEFAULT` is set to `0`.
- **Classification noise (`baseline retrieval`):** Across 4 runs at `temperature=0`, confidence labels shifted on 9 of 30 queries and a single abstain-judge flip on `eval_030` shifted Top-1/Top-5 from 23/27 to 22/26.
- **Precheck generalization (`baseline retrieval`):** Abstentions on the 5 unanswerable `eval_set.json` queries dropped from 5/5 (Precheck v1) to 1/5 (Precheck v2).
- **Phase 3b wiring (`baseline retrieval`, unpinned temperature):** In one unpinned-temperature run with `INVESTIGATOR_SYSTEM_PROMPT` wired in, 3 of 3 answerable queries cited the expected incident (`n=3`) and 8 of 9 generated answers passed the deterministic citation check.

### RAGAS End-to-End Evaluation (`eval_001`–`eval_012`, Candidate A Enabled)
Evaluated once on `eval_001`–`eval_012` in fixed order (`ENABLE_CANDIDATE_A=1`, `MAX_RETRIES_OVERRIDE=0`, `temperature=0.0`, judge `openai/gpt-oss-20b` with `max_tokens=4096`, local `all-MiniLM-L6-v2` embeddings; split across Key A `eval_001`–`006` and separate account Key B `eval_007`–`012`; saved in [`results/ragas_full.jsonl`](results/ragas_full.jsonl), summarized by [`scripts/summarize_ragas.py`](scripts/summarize_ragas.py)). Full per-query table is in [`docs/ragas_rules.md`](docs/ragas_rules.md#9-full-run-results-2026-11-28):

- **Candidate A log agreement & expected rank:** `top1_match = match` (agrees with `results/phase2_candidate_a.jsonl` Top-1, not expected-incident correctness) on `12 of 12` rows. Expected-incident rank in `results/phase2_candidate_a.jsonl`: `1` on `11 of 12` rows and `4` on `eval_004` (`eval_004` retrieved `2e79f2ca` at Top-1 while generating a response that cited the expected incident `11869c1e`).
- **Post-hoc descriptive citation check (not in resume claims):** Comparing 8-character incident ID prefixes against `expected_incident_id` in `results/phase2_candidate_a.jsonl`, `10 of 10` `answer` rows cited their expected incident (`eval_001` also cited a second incident, `f9429508`); `eval_007` and `eval_009` cited none.
- **Terminal state counts (counts only, no abstain-rate framing):** `answer`: `10`, `low_confidence_list`: `2` (`eval_007`, `eval_009`). `"answer: 10"` must not be read as a success rate (e.g., `eval_001` classified `answer`/`HIGH` while stating `"Insufficient evidence"` mid-text).
- **Retrieved lists vs. generated answers:** **2 of the 12 RAGAS rows (`eval_007`, `eval_009`) score retrieved candidate lists (`low_confidence_list`), not generated answers**, for response-dependent metrics (`faithfulness`, `answer_relevancy`). Both expected incidents ranked `1` in `results/phase2_candidate_a.jsonl`, yet the confidence gate rated `LOW` (cause not investigated).
- **Per-metric valid counts & ranges (no averages reported):**
  - `context_precision`: `12 / 12` non-null (`0.5000`–`1.0000`; `1.0` on 5 of 6 Key B rows).
  - `context_recall`: `12 / 12` non-null (`0.3333`–`1.0000`; `1.0` on 4 of 6 Key B rows).
  - `faithfulness`: `11 / 12` non-null (`0.4286`–`0.8889` across `answer` rows; `0.5000`–`0.6667` on the 2 `low_confidence_list` rows; `1` null on `eval_006`).
  - `answer_relevancy`: `8 / 12` non-null (`0.0048`–`0.7225` across all `8` non-null rows, including `low_confidence_list` rows; `0.1854`–`0.7225` across the `6` non-null `answer` rows; `4` nulls). **Not usable here:** scored `low_confidence_list` candidate lists (`0.1394` on `eval_007`, `0.0048` on `eval_009`), scored lower on grounded cited answers (`0.3570` on `eval_008`, `0.1854` on `eval_011`) than on `eval_001`'s `"Insufficient evidence"` text (`0.6518`), and failed on `4 of 12` queries.
- **Null count (`5 / 48` total nulls):** `rate_limit=2` (`eval_002`, `eval_006` `answer_relevancy`: `RateLimitError`), `other=3` non-rate-limit errors (`eval_004`, `eval_010` `answer_relevancy`: `TypeError`; `eval_006` `faithfulness`: `LLMDidNotFinishException`).
- **Groq token totals:** Pipeline `31,910` + Judge `243,958` = `275,868` combined (Key A: `147,462`; Key B: `128,406`).
- **Same-model judge caveat:** The judge (`openai/gpt-oss-20b`) is the same model generating answers, which can inflate scores.
- **`eval_001` outcomes:** Under `max_tokens=4096` and `temperature=0.0`, `eval_001` produced `answer`/`HIGH` (`abstained=False`, `raw_answer == answer`) with `"Insufficient evidence"` mid-text (none of outcomes A, B, or C applies). Three recorded runs produced `refusal` (SSE capture), `answer_insufficient` (RAGAS smoke), and `answer` (RAGAS full), under non-identical configs.

For condensed summary claims traced to committed result files, see [`docs/resume_claims.md`](docs/resume_claims.md).

---

## 🚫 Not Done (Deferred / Out of Scope)

- **React Frontend UI (Phase 3.5):** Only the backend SSE endpoint (`routers/investigate.py`), `classify_terminal` (`services/ui_state.py`), and stubbed tests were built; the React + Vite frontend was skipped.
- **Authentication, Security & Observability (Phase 4):** API authentication, RBAC, prompt-injection defenses, and LangSmith tracing were not implemented.
- **Tool-Calling Structured Log Queries:** Synthetic `logs` rows are stored in PostgreSQL on ingestion, but the agent pipeline retrieves postmortem chunks only and does not execute SQL log queries at inference time.

---

## ⚙️ Environment Variables

```bash
# Required
DATABASE_URL=postgresql://postgres:postgres@localhost:5432/incident_investigator
GROQ_API_KEY=your-groq-api-key
# Optional second account key (also listed in .env.example) used for RAGAS Key B split (eval_007..eval_012)
GROQ_API_KEY2=your-second-groq-api-key

# Optional — OpenAI judge (unused; placeholder in local .env)
OPENAI_API_KEY=your-openai-api-key

# Runtime LLM (defaults to Groq)
RUNTIME_LLM_PROVIDER=groq
RUNTIME_LLM_MODEL=openai/gpt-oss-20b

# Test DB (used by pytest only)
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/incident_investigator_test
```

---

## 🧪 Running Tests

```bash
python -m pytest -q
```

**60 passed, 1 pre-existing `xfailed`** (`test_reranker_separates_billing_idempotency_swap`, synthetic 2-chunk test) against a running Postgres container (`ai-incident-rag-db-1`). `pytest.ini` configures `testpaths = tests` so `python -m pytest -q` runs `tests/` without collecting standalone scripts in `scripts/`. The test suite uses `incident_investigator_test` for DB tests and stubbed unit tests for the SSE endpoint, state classifier, and Candidate A reranker flag.

*Fresh-clone note:* Fresh-clone installation and `pytest` verification ran against the existing local Postgres container (`ai-incident-rag-db-1`, required by endpoint tests during import and lifespan) and reused the existing local HuggingFace model cache (`tests/conftest.py` sets `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1`). Clean-slate DB bring-up, uncached model downloads, and Groq-backed quickstart steps (`scripts/seed_incidents.py` and live `uvicorn` queries) are not verified from a fresh clone.

---


## Known Issues

- **Citation misattribution**: The deterministic citation validator enforces candidate set membership (every cited ID must have been retrieved), but cannot detect semantic misattribution where an in-corpus incident is cited for an unrelated query (e.g., citing a TLS certificate failure for a vague payment complaint).
- **"Insufficient evidence" with citations**: The generator can produce responses stating "Insufficient evidence" while citing related incidents matching individual symptoms. Because valid `[incident: <id>]` citation brackets from retrieved candidates are present, `validate_citations` accepts the answer and `generate_node` leaves `abstained=False`.
- **Confidence judge measures relevance, not answerability**: The confidence gate assesses topical similarity to retrieved chunks rather than factual answerability. Vague or out-of-corpus queries with coincidental keyword matches can receive `MEDIUM` or `HIGH` confidence and reach generation; conversely, in the RAGAS run, `eval_007` and `eval_009` were rated `LOW` even though the expected incident ranked `1` in `results/phase2_candidate_a.jsonl` (cause not investigated).
- **Precheck v2 passes vague queries (`5/5` → `1/5`)**: On baseline retrieval, abstentions on the 5 unanswerable `eval_set.json` queries dropped from `5/5` (Precheck v1) to `1/5` (Precheck v2). Three changes shipped together between those runs (Precheck v2 prompts, retries default set to 0, Option B structural abstain), so the drop is not isolated cleanly; queries that pass precheck continue to retrieval.
- **Abstain-judge / confidence-label instability at `temperature=0`**: On baseline retrieval across 4 runs at `temperature=0`, confidence labels shifted on `9 of 30` `eval_set.json` queries and a single abstain-judge flip on `eval_030` shifted Top-1/Top-5 from `23/27` to `22/26` ([`docs/phase3_eval_findings.md`](docs/phase3_eval_findings.md)).
- **Unpinned generation temperature in Phase 3/3b (`baseline retrieval`)**: Generation in Phase 3 and Phase 3b evaluation runs ran with the provider default temperature (value not recorded) due to an unpinned parameter in `generate_node`. Temperature is now pinned to `0.0` in code (`generate_node(..., temperature=0.0)`).
- **Retries default is 0**: LLM query-rewrite retries gave no measured accuracy gain on the 35-query eval set on baseline retrieval (one main run; 4 of 35 queries retried, 0 of 3 known misses recovered). `MAX_RETRIES_DEFAULT` is set to 0.
- **`ENABLE_GUARD` flag is metadata-only and two LangGraph pipelines exist**: In `services/agent.py`, `retrieve_node` computes both `candidates_guard_on` and `candidates_guard_off` while routing uses unguarded `candidates` (`cands_off`); `ENABLE_GUARD` is read only as logged metadata in `scripts/run_eval_phase3_paced.py`, not by `services/agent.py`. Separately, `services/agent.py` defines both `build_graph()` (runtime graph with generation) and `build_scoring_graph()` (batch-scoring graph that stops before `generate_node` to save tokens).
- **Synthetic reranker unit test (`xfail`)**: `tests/test_phase2.py::test_reranker_separates_billing_idempotency_swap` is marked `@pytest.mark.xfail` because the cross-encoder fails to separate the synthetic 2-chunk billing vs. idempotency swap example (while pipeline-level `eval_001` is a Top-1 hit).
- **`test_graph_retry.py` import-time API call & `precheck_node` logger bug**: An earlier diagnostic script (now moved to `scripts/manual/test_graph_retry.py`) invoked `run_agent(...)` at module top level, which caused root `python -m pytest -q` collection to call Groq until `pytest.ini` added `testpaths = tests`. On a placeholder `.env` API key (`401`), `precheck_node` hit `NameError: name 'logger' is not defined` in `services/agent.py`; `logger = logging.getLogger(__name__)` is now defined.
- **Timeout cleanup limitation**: The worker thread checks `cancel_event` between graph steps, and `join(1.0)` waits at most 1 second on timeout. An in-flight step (such as an external Groq API call) can outlive the lock release, meaning background execution may continue briefly after the client receives a timeout error event.
- **Endpoint tests require running Postgres**: `tests/test_investigate_endpoint.py` and other endpoint tests require Postgres (Docker container `ai-incident-rag-db-1`) to be running, because `main.py` creates database tables on import and initializes the BM25 index during the FastAPI lifespan.
- **Terminal state classification text matching (`eval_001` mid-text defect)**: `classify_terminal` in `services/ui_state.py` matches answer text prefixes (`"This query is too vague"`, `"Retrieved candidate incidents..."`, `"insufficient evidence"`), and inspects `nodes_executed` which is present only in saved evaluation rows. In the RAGAS full run, `eval_001` cited two incidents first and placed `"Insufficient evidence"` mid-text; because `classify_terminal` checks `startswith("insufficient evidence")`, it classified `eval_001` as `answer`/`HIGH` rather than `answer_insufficient`.
- **UI smoke raw trace attribution artifact**: The committed raw capture `results/ui_smoke_raw.txt` predates the worker thread step-attribution fix and logs `1086` tokens under `retrieve` and `0` under `confidence` in its trace. Per-node attribution has since been updated in `routers/investigate.py` to record step duration and token counts directly from worker snapshots at step completion.
- **Offline mode in test suite (`conftest.py`)**: `tests/conftest.py` sets `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` globally so tests run quickly without hanging on network calls. If a test is ever run in an environment lacking locally cached Hugging Face models (`cross-encoder/ms-marco-MiniLM-L-6-v2` or `all-MiniLM-L6-v2`), it will fail with an offline load error rather than downloading from the hub.
- **`sqlalchemy<2.1` pin in `requirements.txt` (resolved)**: An earlier unpinned install in `.venv-ragas` resolved `SQLAlchemy 2.1.9` and failed at import with `ModuleNotFoundError: No module named 'psycopg'` when only `psycopg2-binary` was installed. `sqlalchemy<2.1` is now pinned in `requirements.txt` and `.venv-ragas` (`2.0.58` in `.venv-ragas`).
- **RAGAS Python 3.14 incompatibility (`scikit-network`)**: `ragas==0.4.4` depends on `scikit-network`, which lacks a prebuilt Windows `cp314` wheel and fails building without Visual C++ Build Tools. RAGAS runs in an isolated Python 3.11 virtual environment (`.venv-ragas`).
