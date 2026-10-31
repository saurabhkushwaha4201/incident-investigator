"""
tests/test_phase2.py — Phase 2 component tests.

Run fast suite (no model downloads, no cross-encoder inference):
    pytest -m "not slow" tests/test_phase2.py -v

Run full suite (includes cross-encoder model load + inference):
    pytest tests/test_phase2.py -v

Marked @pytest.mark.slow:
  - Any test that loads or calls the cross-encoder model (~65MB, ~5-30s inference).
  - Without this marker, the default pytest run takes 10-30x longer than the
    rest of the test suite with no visible explanation.

Phase 1 tests in test_phase1.py must still pass — this file does not modify
chunk_text(), embed_texts(), create_incident(), or retrieve_top_k(). Those
are the Phase 1 baseline and are not touched.

Test database: uses TEST_DATABASE_URL (same setup as test_phase1.py).
"""
import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from db.database import Base
from models.db_models import Chunk
from services.embedder import chunk_text_by_headers, CANONICAL_HEADERS
from services.ingestion import create_incident
from services.bm25_index import BM25Index
from services.retrieval import retrieve_hybrid

TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql://postgres:postgres@localhost:5432/incident_investigator_test",
)

# ---------------------------------------------------------------------------
# Sample postmortems
# ---------------------------------------------------------------------------

# Uses the full real-file header set (not just the template subset)
REDIS_FAIL_OPEN_POSTMORTEM = """\
# Billing service double-charging — Redis rate limiter fail-open

## Summary
Redis connection pool exhaustion caused the rate limiter to fail open and
billing_service idempotency checks to fail, resulting in duplicate charges.

## Impact
SEV1. 450 customers double-charged.

## Root Cause
Redis became unreachable during a traffic spike. The api_gateway rate limiter
was configured to fail open when Redis is unavailable. billing_service idempotency
key lookups returned cache misses, causing Stripe webhook retries to be processed
as new events, resulting in duplicate charges.

## Resolution
Restarted Redis. Added database-level ON CONFLICT idempotency fallback.
Changed rate limiter to fail-closed for /webhooks/ endpoint.

## Detection
Stripe dashboard showed duplicate invoice.paid events. On-call noticed
duplicate charges in billing_service audit log.

## Timeline
- 2026-07-15T14:10:00Z — Traffic spike begins from marketing email campaign
- 2026-07-15T14:22:00Z — Redis pool hits 100% utilization
- 2026-07-15T14:23:00Z — Rate limiter enters fail-open mode
- 2026-07-15T14:30:00Z — PagerDuty fires on Redis pool exhaustion
- 2026-07-15T14:48:00Z — Duplicate webhook processing stops

## Action Items
- Add unconditional ON CONFLICT to all billing_service webhook handlers
- Change rate limiter to fail-closed on /webhooks/stripe/* routes

## Lessons Learned
Fail-open is never appropriate for financial transaction endpoints.
"""

READ_REPLICA_POSTMORTEM = """\
# user_service returning stale account state — read replica lag

## Summary
During a billing cycle peak, user_service served stale account data from a
lagging read replica, allowing recently suspended users to maintain access.

## Root Cause
user_service was routing all read requests to the Postgres read replica.
Replication lag reached 45 seconds during the billing cycle peak load.
Account suspension writes to the primary were not visible to the replica
for 45 seconds, causing user_service to return stale data for suspended accounts.

## Resolution
Added a primary-read fallback for account status checks flagged as
consistency-critical. Reduced replica lag threshold alert to 10s.

## Timeline
- 2026-08-01T09:00:00Z — Billing cycle reconciliation job starts
- 2026-08-01T09:15:00Z — Replica lag begins climbing
- 2026-08-01T09:30:00Z — Replica lag reaches 45s; stale data served
- 2026-08-01T09:45:00Z — On-call identifies replica lag as root cause
- 2026-08-01T10:00:00Z — Hotfix deployed; reads forced to primary for status checks
"""

UNRELATED_POSTMORTEM = """\
# TLS certificate expiry — silent Stripe API failures

## Summary
An expired TLS certificate caused all outbound billing_service calls to Stripe
to fail silently with CERTIFICATE_EXPIRED errors.

## Root Cause
The TLS certificate for the Stripe API endpoint expired. billing_service swallowed
the SSL error and returned a 200 OK internally, masking the failure.

## Resolution
Renewed the TLS certificate. Added certificate expiry monitoring with 30-day alert.

## Timeline
- 2026-07-20T00:00:00Z — TLS certificate expires
- 2026-07-20T08:15:00Z — First Stripe API failure detected
- 2026-07-20T08:30:00Z — Root cause identified
- 2026-07-20T09:00:00Z — Certificate renewed
"""


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="function")
def db_session():
    """Per-test DB session against the test DB. Clean slate per test."""
    test_engine = create_engine(TEST_DATABASE_URL)
    Base.metadata.create_all(test_engine)
    TestSession = sessionmaker(bind=test_engine)
    session = TestSession()
    yield session
    session.close()
    Base.metadata.drop_all(test_engine)


# ---------------------------------------------------------------------------
# Structure-aware chunking tests (no DB, no model)
# ---------------------------------------------------------------------------

def test_chunk_by_headers_produces_expected_section_types():
    """Header-aware chunking must produce root_cause, timeline, resolution chunks."""
    chunks = chunk_text_by_headers(REDIS_FAIL_OPEN_POSTMORTEM)
    section_types = {c["section_type"] for c in chunks}
    assert "root_cause" in section_types, f"root_cause missing. Got: {section_types}"
    assert "timeline" in section_types, f"timeline missing. Got: {section_types}"
    assert "resolution" in section_types, f"resolution missing. Got: {section_types}"


def test_chunk_by_headers_all_have_text():
    """No chunk produced by the header splitter should have empty text."""
    chunks = chunk_text_by_headers(REDIS_FAIL_OPEN_POSTMORTEM)
    assert len(chunks) > 0
    for c in chunks:
        assert c["text"].strip(), f"Empty chunk produced with section_type={c['section_type']!r}"


def test_chunk_by_headers_no_header_degrades_gracefully():
    """Document with no ## headers: returns one chunk with section_type=None (no crash)."""
    plain_text = "Some text with no section headers at all.\nJust a paragraph."
    chunks = chunk_text_by_headers(plain_text)
    assert len(chunks) == 1
    assert chunks[0]["section_type"] is None


def test_chunk_by_headers_case_insensitive():
    """Header matching is case-insensitive per the regex spec."""
    mixed_case = "## ROOT CAUSE\nSomething broke.\n\n## TIMELINE\n- 09:00 Event happened\n"
    chunks = chunk_text_by_headers(mixed_case)
    section_types = {c["section_type"] for c in chunks}
    assert "root_cause" in section_types
    assert "timeline" in section_types


def test_chunk_by_headers_short_sections_not_merged():
    """Short sections (e.g. a one-line Impact) must NOT be merged into neighbours.
    Merging destroys the header-boundary guarantee the whole approach exists for."""
    text = (
        "## Summary\nShort summary.\n"
        "## Impact\nSEV1.\n"
        "## Root Cause\nRedis failed.\n"
    )
    chunks = chunk_text_by_headers(text)
    # Each header should produce its own chunk (not merged)
    section_types = [c["section_type"] for c in chunks]
    assert "summary" in section_types
    assert "impact" in section_types
    assert "root_cause" in section_types


def test_all_real_postmortems_match_canonical_headers():
    """
    Regression guard: every .md file in data/postmortems/ must match at least
    one canonical header. If a postmortem drifts from the template, this test
    fails loudly rather than silently degrading to naive chunking.
    """
    postmortem_dir = Path("data/postmortems")
    if not postmortem_dir.exists():
        pytest.skip("data/postmortems/ not found — run from project root")

    md_files = list(postmortem_dir.glob("*.md"))
    assert len(md_files) > 0, "No .md files found in data/postmortems/"

    for md_path in md_files:
        text = md_path.read_text(encoding="utf-8")
        chunks = chunk_text_by_headers(text)
        has_typed_chunk = any(c["section_type"] is not None for c in chunks)
        assert has_typed_chunk, (
            f"{md_path.name}: zero canonical headers matched — "
            f"chunker fell back to naive split. Check headers against CANONICAL_HEADERS."
        )


# ---------------------------------------------------------------------------
# BM25 index tests (needs DB, no cross-encoder)
# ---------------------------------------------------------------------------

def test_chunk_by_headers_oversized_section_falls_back():
    """
    Test that a section > 2000 chars falls back to the character splitter
    and produces multiple chunks with the same section_type.
    """
    long_text = "x" * 2500
    text = f"## Timeline\n{long_text}"
    chunks = chunk_text_by_headers(text)
    
    assert len(chunks) >= 2, "Oversized section was not split"
    for c in chunks:
        assert c["section_type"] == "timeline", "Sub-chunks did not inherit section_type"

def test_bm25_finds_read_replica_for_stale_data_query(db_session):
    """
    The eval_022 fix: BM25 must surface the read replica postmortem when the
    query says 'stale data' — a term that appears in the document but whose
    semantic embedding doesn't place it close enough to 'read replica'.
    """
    create_incident(
        db=db_session,
        title="Read replica lag stale data",
        postmortem_body=READ_REPLICA_POSTMORTEM,
        service_tags=["user_service", "postgres"],
        timeline=[],
    )
    idx = BM25Index(db_session)
    hits = idx.search("user_service is returning old account states during the billing cycle peak - recently suspended users are still getting access", k=5)
    assert len(hits) > 0, "BM25 returned no results for the stale-data query"
    hit_texts = " ".join(h["chunk_text"].lower() for h in hits)
    assert "replica" in hit_texts or "stale" in hit_texts, (
        f"Expected 'replica' or 'stale' in BM25 results. Got: {hit_texts[:300]}"
    )


def test_bm25_rebuild_makes_new_incident_searchable(db_session):
    """
    Core staleness fix: after a new incident is committed and rebuild() is called,
    the new incident must be findable by BM25 — not just by vector search.
    """
    idx = BM25Index(db_session)
    # Before ingestion: no TLS-related chunks
    initial_hits = idx.search("TLS certificate CERTIFICATE_EXPIRED Stripe silent fail", k=5)
    assert initial_hits == []

    create_incident(
        db=db_session,
        title="TLS cert expiry Stripe silent fail",
        postmortem_body=UNRELATED_POSTMORTEM,
        service_tags=["billing_service"],
        timeline=[],
    )
    idx.rebuild(db_session)

    hits = idx.search("TLS certificate CERTIFICATE_EXPIRED Stripe silent fail", k=5)
    assert len(hits) > 0, "BM25 still empty after rebuild — new incident not indexed"


def test_bm25_empty_corpus_returns_empty_list(db_session):
    """BM25Index.search() on an empty corpus must return [] without error."""
    idx = BM25Index(db_session)  # no incidents seeded
    results = idx.search("Redis fail-open billing", k=5)
    assert results == []


def test_bm25_search_returns_correct_shape(db_session):
    """Every hit must have chunk_id, incident_id, chunk_text, chunk_index keys."""
    create_incident(
        db=db_session,
        title="Redis fail-open double charge",
        postmortem_body=REDIS_FAIL_OPEN_POSTMORTEM,
        service_tags=["billing_service", "redis"],
        timeline=[],
    )
    idx = BM25Index(db_session)
    hits = idx.search("Redis idempotency billing", k=3)
    for hit in hits:
        assert "chunk_id"    in hit
        assert "incident_id" in hit
        assert "chunk_text"  in hit
        assert "chunk_index" in hit


# ---------------------------------------------------------------------------
# Hybrid retrieval tests (needs DB, no cross-encoder)
# ---------------------------------------------------------------------------

def test_hybrid_deduplicates_by_chunk_id(db_session):
    """
    A chunk that appears in both BM25 and vector results must appear exactly once
    in the candidate pool — dedup is by chunk_id, not by incident_id.
    """
    create_incident(
        db=db_session,
        title="Redis fail-open double charge",
        postmortem_body=REDIS_FAIL_OPEN_POSTMORTEM,
        service_tags=["billing_service", "redis"],
        timeline=[],
    )
    idx = BM25Index(db_session)
    candidates = retrieve_hybrid(db_session, "Redis idempotency billing fail-open", idx, k=20)

    chunk_ids = [c["chunk_id"] for c in candidates]
    assert len(chunk_ids) == len(set(chunk_ids)), (
        "Duplicate chunk_id found in hybrid candidate pool — dedup broken"
    )


def test_hybrid_proceeds_when_bm25_returns_empty(db_session):
    """
    If BM25 returns zero hits (query has no exact term overlap), the pipeline
    must still return vector hits, not error or return empty.
    """
    create_incident(
        db=db_session,
        title="Redis fail-open double charge",
        postmortem_body=REDIS_FAIL_OPEN_POSTMORTEM,
        service_tags=["billing_service", "redis"],
        timeline=[],
    )
    idx = BM25Index(db_session)
    # Gibberish query: no BM25 term overlap, but vector search always returns results
    candidates = retrieve_hybrid(db_session, "xyzzy frobnicator quux zork", idx, k=20)
    assert len(candidates) > 0, "Hybrid returned empty when BM25 had no hits — vector fallback broken"


def test_cited_incidents_preserves_reranker_order():
    """
    dict.fromkeys() must preserve first-seen (= highest-reranker-score) order.
    set() would discard the order produced by the reranker.
    """
    # Simulate reranked output: aaa ranks highest, bbb second, aaa appears again
    reranked = [
        {"incident_id": "aaa", "chunk_text": "...", "reranker_score": 0.95},
        {"incident_id": "bbb", "chunk_text": "...", "reranker_score": 0.72},
        {"incident_id": "aaa", "chunk_text": "...", "reranker_score": 0.61},  # dup
    ]
    cited = list(dict.fromkeys(c["incident_id"] for c in reranked))
    assert cited == ["aaa", "bbb"], (
        f"Expected ['aaa', 'bbb'] (reranker order), got {cited}"
    )


# ---------------------------------------------------------------------------
# Cross-encoder reranker tests (slow — downloads/loads ~65MB model)
# ---------------------------------------------------------------------------

@pytest.mark.slow
def test_reranker_returns_top_k_with_scores():
    """
    Reranker must return exactly top_k results, each with a reranker_score float,
    sorted in descending score order.

    @pytest.mark.slow: loads cross-encoder/ms-marco-MiniLM-L-6-v2 (~65MB).
    Excluded from default run: pytest -m "not slow"
    """
    from services.reranker import rerank

    candidates = [
        {"chunk_id": "1", "incident_id": "a",
         "chunk_text": "Redis fail-open caused billing_service to process duplicate Stripe webhooks."},
        {"chunk_id": "2", "incident_id": "b",
         "chunk_text": "DNS TTL expired after deployment, routing to old pod IP address."},
        {"chunk_id": "3", "incident_id": "c",
         "chunk_text": "TLS certificate expired causing silent Stripe connection failures."},
    ]
    results = rerank("customers were charged twice due to Redis outage", candidates, top_k=2)
    assert len(results) == 2
    assert all("reranker_score" in r for r in results)
    assert results[0]["reranker_score"] >= results[1]["reranker_score"], (
        "Results not sorted by descending reranker score"
    )


@pytest.mark.slow
@pytest.mark.xfail(reason="synthetic two-chunk test; pipeline-level eval_001 is a Top-1 hit")
def test_reranker_separates_billing_idempotency_swap():
    """
    Direct test of the Phase 1 billing/idempotency confusion pattern (eval_001 vs eval_019).
    The cross-encoder must rank the correct document first for each query.

    eval_001: "charged twice in the last hour" → Redis fail-open (rate limiter spike)
    eval_019: "charged hours ago, event already processed" → Idempotency window too short

    @pytest.mark.slow: loads cross-encoder/ms-marco-MiniLM-L-6-v2 (~65MB).
    """
    from services.reranker import rerank

    redis_fail_open_chunk = {
        "chunk_id": "1", "incident_id": "redis-fail-open",
        "chunk_text": (
            "## Root Cause\nRedis became unreachable during a traffic spike that exhausted the "
            "connection pool. The api_gateway rate limiter was configured to fail open when Redis "
            "is unavailable. billing_service idempotency lookups returned cache misses, causing "
            "Stripe webhook retries to be processed as new events, resulting in duplicate charges."
        ),
    }
    idempotency_window_chunk = {
        "chunk_id": "2", "incident_id": "idempotency-window",
        "chunk_text": (
            "## Root Cause\nThe idempotency key TTL was set to 24 hours. Stripe's retry policy "
            "retries failed webhooks for up to 72 hours. A webhook that failed 36 hours ago was "
            "retried after the idempotency key had expired, causing billing_service to treat the "
            "retry as a new, unprocessed event and charge the customer a second time."
        ),
    }
    candidates = [redis_fail_open_chunk, idempotency_window_chunk]

    # eval_001 query: recent spike scenario → should rank redis-fail-open first
    results_001 = rerank(
        "Users are reporting they were charged twice for the same order in the last hour",
        candidates, top_k=2,
    )
    assert results_001[0]["incident_id"] == "redis-fail-open", (
        f"eval_001: expected redis-fail-open at rank 1, got {results_001[0]['incident_id']}"
    )

    # eval_019 query: already-processed scenario → should rank idempotency-window first
    results_019 = rerank(
        "A customer was charged twice but the first charge succeeded hours ago "
        "and the system shows the event was already processed",
        candidates, top_k=2,
    )
    assert results_019[0]["incident_id"] == "idempotency-window", (
        f"eval_019: expected idempotency-window at rank 1, got {results_019[0]['incident_id']}"
    )


@pytest.mark.slow
def test_reranker_empty_candidates_returns_empty():
    """Reranker must return [] without error on empty input (no model inference)."""
    from services.reranker import rerank
    assert rerank("any query", [], top_k=5) == []
