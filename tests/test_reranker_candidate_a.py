"""
tests/test_reranker_candidate_a.py — Unit test for Candidate A cross-encoder input formatting.

Uses a stubbed cross-encoder and stubbed title cache (no DB calls, no model inference).
"""
import services.reranker as reranker_mod


class _StubCrossEncoder:
    def __init__(self):
        self.last_pairs = None

    def predict(self, pairs):
        self.last_pairs = list(pairs)
        return [1.0 - idx * 0.1 for idx in range(len(pairs))]


def test_rerank_candidate_a_flag_toggles_title_prefix(monkeypatch):
    """
    Verify rerank() formats candidate text as f"{title}. {chunk_text}" when
    ENABLE_CANDIDATE_A is on (default "1") and plain chunk_text when off ("0").
    """
    stub_ce = _StubCrossEncoder()
    monkeypatch.setattr(reranker_mod, "_reranker", stub_ce)
    monkeypatch.setattr(
        reranker_mod,
        "_INCIDENT_TITLE_CACHE",
        {"inc-abc": "Billing double-charge — Redis fail-open"},
    )

    candidates = [
        {
            "chunk_id": "c1",
            "incident_id": "inc-abc",
            "chunk_text": "## Root Cause\nRate limiter failed open.",
        }
    ]

    # Default (unset -> defaults to "1")
    monkeypatch.delenv("ENABLE_CANDIDATE_A", raising=False)
    reranker_mod.rerank("charged twice", candidates, top_k=1)
    assert stub_ce.last_pairs == [
        ("charged twice", "Billing double-charge — Redis fail-open. ## Root Cause\nRate limiter failed open.")
    ]

    # Explicitly off ("0")
    monkeypatch.setenv("ENABLE_CANDIDATE_A", "0")
    reranker_mod.rerank("charged twice", candidates, top_k=1)
    assert stub_ce.last_pairs == [
        ("charged twice", "## Root Cause\nRate limiter failed open.")
    ]

    # Explicitly on ("1")
    monkeypatch.setenv("ENABLE_CANDIDATE_A", "1")
    reranker_mod.rerank("charged twice", candidates, top_k=1)
    assert stub_ce.last_pairs == [
        ("charged twice", "Billing double-charge — Redis fail-open. ## Root Cause\nRate limiter failed open.")
    ]
