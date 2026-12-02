import pytest
from services.agent import apply_ranking_guard

def test_guard_blocks_demotion():
    # Attempt-0 candidates: c1 is top-1 with score 10.0
    a0_cands = [
        {"chunk_id": "c1", "incident_id": "inc1", "reranker_score": 10.0},
        {"chunk_id": "c2", "incident_id": "inc2", "reranker_score": 8.0},
        {"chunk_id": "c3", "incident_id": "inc3", "reranker_score": 6.0},
        {"chunk_id": "c4", "incident_id": "inc4", "reranker_score": 4.0},
        {"chunk_id": "c5", "incident_id": "inc5", "reranker_score": 2.0},
    ]

    # Retry candidates: retry-only chunk c_retry has score 11.0 (+1.0 over c1, which is < 2.0 margin)
    retry_cands = [
        {"chunk_id": "c_retry", "incident_id": "inc_retry", "reranker_score": 11.0},
        {"chunk_id": "c1", "incident_id": "inc1", "reranker_score": 9.5},
        {"chunk_id": "c2", "incident_id": "inc2", "reranker_score": 8.0},
        {"chunk_id": "c3", "incident_id": "inc3", "reranker_score": 6.0},
        {"chunk_id": "c4", "incident_id": "inc4", "reranker_score": 4.0},
    ]

    guarded = apply_ranking_guard(a0_cands, retry_cands, margin=2.0)

    # Guard blocks demotion: c1 is restored to rank 1
    assert guarded[0]["chunk_id"] == "c1"
    # Attempt-0 top-1 chunk stays in the top 5
    top5_chunks = [c["chunk_id"] for c in guarded[:5]]
    assert "c1" in top5_chunks
    assert len(guarded) == 5


def test_guard_allows_clearly_better_retry_chunk():
    # Attempt-0 candidates: c1 is top-1 with score 10.0
    a0_cands = [
        {"chunk_id": "c1", "incident_id": "inc1", "reranker_score": 10.0},
        {"chunk_id": "c2", "incident_id": "inc2", "reranker_score": 8.0},
        {"chunk_id": "c3", "incident_id": "inc3", "reranker_score": 6.0},
        {"chunk_id": "c4", "incident_id": "inc4", "reranker_score": 4.0},
        {"chunk_id": "c5", "incident_id": "inc5", "reranker_score": 2.0},
    ]

    # Retry candidates: retry-only chunk c_better has score 13.0 (+3.0 over c1, which is >= 2.0 margin)
    # c1 fell out of top 5 in raw retry ranking
    retry_cands = [
        {"chunk_id": "c_better", "incident_id": "inc_better", "reranker_score": 13.0},
        {"chunk_id": "c2", "incident_id": "inc2", "reranker_score": 8.0},
        {"chunk_id": "c3", "incident_id": "inc3", "reranker_score": 6.0},
        {"chunk_id": "c4", "incident_id": "inc4", "reranker_score": 4.0},
        {"chunk_id": "c6", "incident_id": "inc6", "reranker_score": 1.0},
    ]

    guarded = apply_ranking_guard(a0_cands, retry_cands, margin=2.0)

    # Retry-only chunk c_better is clearly better (+3.0 >= 2.0), so it takes rank 1
    assert guarded[0]["chunk_id"] == "c_better"
    # Attempt-0 top-1 chunk c1 must still stay in the top 5
    top5_chunks = [c["chunk_id"] for c in guarded[:5]]
    assert "c1" in top5_chunks
    assert len(guarded) == 5


def test_guard_blocks_former_rank2_chunk_without_margin():
    # Attempt-0 candidates: c1 is top-1 (score 10.0), c2 is rank-2 (score 8.0)
    a0_cands = [
        {"chunk_id": "c1", "incident_id": "inc1", "reranker_score": 10.0},
        {"chunk_id": "c2", "incident_id": "inc2", "reranker_score": 8.0},
        {"chunk_id": "c3", "incident_id": "inc3", "reranker_score": 6.0},
        {"chunk_id": "c4", "incident_id": "inc4", "reranker_score": 4.0},
        {"chunk_id": "c5", "incident_id": "inc5", "reranker_score": 2.0},
    ]

    # Retry candidates: former rank-2 chunk c2 is promoted to score 11.0 (+1.0 over c1, < 2.0 margin)
    retry_cands = [
        {"chunk_id": "c2", "incident_id": "inc2", "reranker_score": 11.0},
        {"chunk_id": "c1", "incident_id": "inc1", "reranker_score": 9.5},
        {"chunk_id": "c3", "incident_id": "inc3", "reranker_score": 6.0},
        {"chunk_id": "c4", "incident_id": "inc4", "reranker_score": 4.0},
        {"chunk_id": "c5", "incident_id": "inc5", "reranker_score": 2.0},
    ]

    guarded = apply_ranking_guard(a0_cands, retry_cands, margin=2.0)

    # Promotion without margin is blocked: c1 restored to rank 1
    assert guarded[0]["chunk_id"] == "c1"
    top5_chunks = [c["chunk_id"] for c in guarded[:5]]
    assert "c1" in top5_chunks
    assert "c2" in top5_chunks
    assert len(guarded) == 5


def test_guard_raises_on_missing_score_key():
    # Attempt-0 candidate missing both 'reranker_score' and 'score'
    a0_cands = [
        {"chunk_id": "c1", "incident_id": "inc1"},
        {"chunk_id": "c2", "incident_id": "inc2", "reranker_score": 8.0},
    ]
    retry_cands = [
        {"chunk_id": "c2", "incident_id": "inc2", "reranker_score": 11.0},
        {"chunk_id": "c1", "incident_id": "inc1", "reranker_score": 9.5},
    ]

    with pytest.raises(KeyError, match="Candidate dict missing required score key"):
        apply_ranking_guard(a0_cands, retry_cands, margin=2.0)

    # Retry candidate missing both 'reranker_score' and 'score'
    a0_cands_valid = [
        {"chunk_id": "c1", "incident_id": "inc1", "reranker_score": 10.0},
    ]
    retry_cands_invalid = [
        {"chunk_id": "c2", "incident_id": "inc2"},
    ]

    with pytest.raises(KeyError, match="Candidate dict missing required score key"):
        apply_ranking_guard(a0_cands_valid, retry_cands_invalid, margin=2.0)


def test_retrieve_node_honors_enable_guard_env(monkeypatch):
    """retrieve_node honors ENABLE_GUARD ('1' uses cands_on, '0' uses cands_off) on retries."""
    from services.agent import AgentState, retrieve_node

    class DummyDB:
        def close(self):
            pass

    a0_c1 = {
        "chunk_id": "c1",
        "incident_id": "11111111-1111-1111-1111-111111111111",
        "chunk_text": "Attempt 0 top chunk",
        "chunk_summary": "Summary 1",
        "reranker_score": 10.0,
    }
    retry_c2 = {
        "chunk_id": "c_retry",
        "incident_id": "22222222-2222-2222-2222-222222222222",
        "chunk_text": "Retry top chunk",
        "chunk_summary": "Summary 2",
        "reranker_score": 11.0,
    }

    def fake_scores(query, cands, top_k=20):
        score_map = {"c1": 9.5, "c_retry": 11.0}  # retry leads +1.0 over a0_c1's 10.0 (< 2.0 margin)
        out = [{**c, "reranker_score": score_map[c["chunk_id"]]} for c in cands]
        out.sort(key=lambda x: -x["reranker_score"])
        return out[:top_k]

    monkeypatch.setattr("services.agent.SessionLocal", lambda: DummyDB())
    monkeypatch.setattr("services.agent.BM25Index", lambda db: object())
    monkeypatch.setattr("services.agent.retrieve_hybrid", lambda db, q, idx: [dict(retry_c2)])
    monkeypatch.setattr("services.agent.rerank_by_summary", fake_scores)
    monkeypatch.setattr("services.agent.rerank", fake_scores)

    state = AgentState(
        query="orig",
        rewritten_query="retry query",
        retry_count=1,
        candidates=[dict(a0_c1)],
        attempt0_candidates=[dict(a0_c1)],
    )

    monkeypatch.setenv("ENABLE_GUARD", "1")
    res_on = retrieve_node(state)
    assert res_on["candidates"][0]["chunk_id"] == "c1"
    assert res_on["candidates_guard_on"][0]["chunk_id"] == "c1"
    assert res_on["candidates_guard_off"][0]["chunk_id"] == "c_retry"

    monkeypatch.setenv("ENABLE_GUARD", "0")
    res_off = retrieve_node(state)
    assert res_off["candidates"][0]["chunk_id"] == "c_retry"
    assert res_off["candidates_guard_on"][0]["chunk_id"] == "c1"
    assert res_off["candidates_guard_off"][0]["chunk_id"] == "c_retry"
