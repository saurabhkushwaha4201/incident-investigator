"""
tests/test_final_config.py — Synthetic unit tests verifying final Phase 3 configuration (Batch H).

Covers:
a) Precheck v2 strings in services/agent.py equal docs/precheck_v2_system.txt and docs/precheck_v2_user.txt byte for byte.
b) Option B: LOW label with retry budget exhausted returns deterministic titles list with low_confidence=True and zero generate calls.
c) Confidence check routing: MEDIUM and HIGH route to generate.
d) Precheck rejection returns refusal without calling retrieval.
e) get_max_retries() default equals 0 when MAX_RETRIES_OVERRIDE is unset.
f) Synthetic test for low_confidence_list action handling in score_all and verify_run.
"""
import json
import os
import pytest
from unittest.mock import MagicMock

from services.agent import (
    PRECHECK_SYSTEM_PROMPT,
    PRECHECK_USER_TEMPLATE,
    AgentState,
    get_max_retries,
    MAX_RETRIES_DEFAULT,
    precheck_node,
    abstain_node,
    route_after_precheck,
    route_after_confidence,
)
from services.llm import AbstainResult
from scripts.score_all import classify_row


def test_precheck_strings_match_files():
    """Verify precheck prompt strings in services/agent.py match prompt text files byte for byte."""
    sys_path = os.path.join("docs", "precheck_v2_system.txt")
    user_path = os.path.join("docs", "precheck_v2_user.txt")

    with open(sys_path, "r", encoding="utf-8") as f:
        expected_sys = f.read().rstrip("\r\n")

    with open(user_path, "r", encoding="utf-8") as f:
        expected_user = f.read().rstrip("\r\n")

    assert PRECHECK_SYSTEM_PROMPT.rstrip("\r\n") == expected_sys, "PRECHECK_SYSTEM_PROMPT mismatch"
    assert PRECHECK_USER_TEMPLATE.rstrip("\r\n") == expected_user, "PRECHECK_USER_TEMPLATE mismatch"


def test_max_retries_default_is_zero(monkeypatch):
    """Verify get_max_retries() returns 0 by default when MAX_RETRIES_OVERRIDE is unset."""
    monkeypatch.delenv("MAX_RETRIES_OVERRIDE", raising=False)
    assert MAX_RETRIES_DEFAULT == 0
    assert get_max_retries() == 0


def test_option_b_low_confidence_titles_list(monkeypatch):
    """
    Verify Option B: when confidence is LOW and judge returns abstain=False,
    abstain_node returns a deterministic candidate list with low_confidence=True,
    abstained=False, and ZERO calls to generate.
    Uses real candidate dict shape (no 'title' key; resolved via get_incident_title).
    """
    def fail_generate(*args, **kwargs):
        raise AssertionError("generate() must not be called under Option B!")

    monkeypatch.setattr("services.agent.generate", fail_generate)
    monkeypatch.setattr(
        "services.agent.check_abstain",
        lambda query, summaries: AbstainResult(abstain=False, reasoning="Partial match in chunk 1"),
    )

    title_map = {
        "inc_001": "Postgres connection pool leak",
        "inc_002": "Redis fail-open",
    }
    monkeypatch.setattr("services.agent.get_incident_title", lambda iid: title_map.get(iid, iid))

    state = AgentState(
        query="Database connections timing out",
        candidates=[
            {
                "chunk_id": "c1",
                "incident_id": "inc_001",
                "chunk_text": "## Root Cause\nExhausted connection pool caused cascading query timeouts across services.",
                "chunk_index": 0,
                "chunk_summary": "Exhausted pool caused timeouts.",
                "section_type": "Root Cause",
                "reranker_score": 0.85,
            },
            {
                "chunk_id": "c2",
                "incident_id": "inc_002",
                "chunk_text": "## Root Cause\nRedis rate limiter degraded and failed open under surge.",
                "chunk_index": 1,
                "chunk_summary": "Rate limiter degraded.",
                "section_type": "Root Cause",
                "reranker_score": 0.40,
            },
        ],
        confidence="LOW",
        retry_count=0,
    )

    result = abstain_node(state)

    assert result["abstained"] is False
    assert result["low_confidence"] is True
    assert result["abstain_node_called"] is True
    assert result["abstain_reasoning"] == "Partial match in chunk 1"
    assert "Retrieved candidate incidents (low confidence):" in result["answer"]
    assert "Postgres connection pool leak" in result["answer"]
    assert "Redis fail-open" in result["answer"]


def test_option_b_real_candidate_shape_resolves_titles_without_uuids(monkeypatch):
    """
    Verify Option B with real candidate dict shape (keys chunk_id, incident_id, chunk_text,
    chunk_index, chunk_summary, section_type, reranker_score; NO title key).
    Title lookup is monkeypatched: titles appear in output, raw incident UUIDs do not appear as titles.
    Short summaries (<20 chars) fallback to chunk_text excerpt.
    """
    def fail_generate(*args, **kwargs):
        raise AssertionError("generate() must not be called under Option B!")

    monkeypatch.setattr("services.agent.generate", fail_generate)
    monkeypatch.setattr(
        "services.agent.check_abstain",
        lambda query, summaries: AbstainResult(abstain=False, reasoning="Partial match in chunk 1"),
    )

    uuid_1 = "5fa4e3cb-5088-4ad0-826b-1d050083b130"
    uuid_2 = "0b13ae71-7b6b-4f98-9e66-001a97a8d980"

    title_lookup = {
        uuid_1: "Thundering herd cache flush",
        uuid_2: "DNS TTL stale post deploy",
    }
    monkeypatch.setattr("services.agent.get_incident_title", lambda iid: title_lookup.get(iid, iid))

    state = AgentState(
        query="Database connections timing out",
        candidates=[
            {
                "chunk_id": "c1",
                "incident_id": uuid_1,
                "chunk_text": "## Summary\nOn 14 August 2026 a cache flush triggered a thundering herd against primary db.",
                "chunk_index": 0,
                "chunk_summary": "Impact: SEV2.",  # under 20 chars -> falls back to chunk_text[:150]
                "section_type": "Summary",
                "reranker_score": 0.85,
            },
            {
                "chunk_id": "c2",
                "incident_id": uuid_2,
                "chunk_text": "## Root Cause\nDNS records were updated but TTL remained at 86400 seconds.",
                "chunk_index": 1,
                "chunk_summary": "DNS records were updated but TTL was stale for 24 hours.",  # > 20 chars
                "section_type": "Root Cause",
                "reranker_score": 0.40,
            },
        ],
        confidence="LOW",
        retry_count=0,
    )

    result = abstain_node(state)

    ans = result["answer"]
    # Resolved titles must appear
    assert "Thundering herd cache flush" in ans
    assert "DNS TTL stale post deploy" in ans
    # UUIDs must not appear as titles in the formatted entries (e.g. "1. 5fa4e3cb...")
    assert f"1. {uuid_1}" not in ans
    assert f"2. {uuid_2}" not in ans
    # Summary fallback for short chunk_summary:
    assert "On 14 August 2026 a cache flush triggered a thundering herd" in ans
    assert "DNS records were updated but TTL was stale for 24 hours" in ans


def test_option_b_deduplication_by_incident(monkeypatch):
    """
    Verify Option B deduplicates candidates by incident_id so that multiple chunks
    from the same incident produce exactly one entry in the returned list.
    """
    def fail_generate(*args, **kwargs):
        raise AssertionError("generate() must not be called under Option B!")

    monkeypatch.setattr("services.agent.generate", fail_generate)
    monkeypatch.setattr(
        "services.agent.check_abstain",
        lambda query, summaries: AbstainResult(abstain=False, reasoning="Partial match"),
    )

    inc_dup = "inc_common_001"
    inc_other = "inc_other_002"

    title_lookup = {
        inc_dup: "Incident Alpha Common",
        inc_other: "Incident Beta Other",
    }
    monkeypatch.setattr("services.agent.get_incident_title", lambda iid: title_lookup.get(iid, iid))

    state = AgentState(
        query="Server errors",
        candidates=[
            {
                "chunk_id": "c1",
                "incident_id": inc_dup,
                "chunk_text": "Chunk 1 text from incident Alpha",
                "chunk_index": 0,
                "chunk_summary": "Summary of chunk 1 from Alpha",
                "section_type": "Summary",
                "reranker_score": 0.90,
            },
            {
                "chunk_id": "c2",
                "incident_id": inc_dup,  # duplicate incident
                "chunk_text": "Chunk 2 root cause from incident Alpha",
                "chunk_index": 1,
                "chunk_summary": "Root cause chunk of Alpha",
                "section_type": "Root Cause",
                "reranker_score": 0.85,
            },
            {
                "chunk_id": "c3",
                "incident_id": inc_other,
                "chunk_text": "Chunk 3 text from incident Beta",
                "chunk_index": 0,
                "chunk_summary": "Summary of Beta incident",
                "section_type": "Summary",
                "reranker_score": 0.70,
            },
        ],
        confidence="LOW",
        retry_count=0,
    )

    result = abstain_node(state)
    lines = [line for line in result["answer"].splitlines() if line.strip() and not line.startswith("Retrieved")]
    # Should only have 2 entries (Alpha and Beta), not 3
    assert len(lines) == 2
    assert "1. Incident Alpha Common:" in lines[0]
    assert "2. Incident Beta Other:" in lines[1]
    assert "Summary of chunk 1 from Alpha" in lines[0]  # Kept the first (highest-ranked) chunk


def test_routing_after_confidence(monkeypatch):
    """Verify MEDIUM and HIGH route to generate; LOW with budget exhausted routes to abstain."""
    monkeypatch.delenv("MAX_RETRIES_OVERRIDE", raising=False)

    s_med = AgentState(query="q", confidence="MEDIUM")
    assert route_after_confidence(s_med) == "generate"

    s_high = AgentState(query="q", confidence="HIGH")
    assert route_after_confidence(s_high) == "generate"

    s_low = AgentState(query="q", confidence="LOW", retry_count=0)
    assert route_after_confidence(s_low) == "abstain"


def test_precheck_rejection_without_retrieval(monkeypatch):
    """Verify precheck rejection flags abstained=True and routes to end without retrieval."""
    monkeypatch.setattr(
        "services.llm.generate_structured",
        lambda prompt, system=None: {"is_specific_enough": False, "reasoning": "Vague query"},
    )

    state = AgentState(query="system broken")
    result = precheck_node(state)

    assert result.get("abstained") is True
    assert "too vague" in result.get("answer", "")

    state_after = AgentState(query="system broken", abstained=True)
    assert route_after_precheck(state_after) == "end"


def test_synthetic_low_confidence_list_scoring_and_verify(tmp_path, monkeypatch):
    """
    Synthetic test verifying that low_confidence_list:
    1. On answerable queries: computes ranks and is not marked as false abstain in classify_row.
    2. Passes verify_run terminal action validation.
    """
    eval_set = {
        "eval_synth_ans": {
            "id": "eval_synth_ans",
            "expected_source_doc": "Redis fail-open",
        },
        "eval_synth_unans": {
            "id": "eval_synth_unans",
            "expected_source_doc": None,
        },
    }
    title_to_id = {"Redis fail-open": "inc_redis"}

    # 1. Answerable query producing low_confidence_list
    row_ans = [
        {
            "eval_id": "eval_synth_ans",
            "attempt": 0,
            "action": "low_confidence_list",
            "abstain_source": "none",
            "top5": [["c1", "inc_redis", 0.95]],
            "guard_on_top5": [["c1", "inc_redis", 0.95]],
            "guard_off_top5": [["c1", "inc_redis", 0.95]],
        }
    ]
    cl_ans = classify_row("eval_synth_ans", row_ans, eval_set, title_to_id)
    assert cl_ans["is_abstained"] is False
    assert cl_ans["rank_on"] == 1
    assert cl_ans["action"] == "low_confidence_list"

    # 2. Unanswerable query producing low_confidence_list
    row_unans = [
        {
            "eval_id": "eval_synth_unans",
            "attempt": 0,
            "action": "low_confidence_list",
            "abstain_source": "none",
            "top5": [["c2", "inc_other", 0.80]],
            "guard_on_top5": [["c2", "inc_other", 0.80]],
            "guard_off_top5": [["c2", "inc_other", 0.80]],
        }
    ]
    cl_unans = classify_row("eval_synth_unans", row_unans, eval_set, title_to_id)
    assert cl_unans["is_abstained"] is False
    assert cl_unans["action"] == "low_confidence_list"

    # 3. Verify terminal action set in verify_run.py
    from scripts.verify_run import parse_args
    # terminal_actions in verify_run includes low_confidence_list
    dummy_file = tmp_path / "test_synth.jsonl"
    eval_file = tmp_path / "eval.json"
    eval_file.write_text(json.dumps([{"id": "eval_synth_ans", "expected_source_doc": "Redis fail-open"}]))

    row_data = {
        "eval_id": "eval_synth_ans",
        "attempt": 0,
        "action": "low_confidence_list",
        "abstain_source": "none",
        "abstain_node_called": True,
        "dirty": False,
        "llm_cache_disabled": True,
        "max_retries_override": "0",
        "MAX_RETRIES": 0,
        "per_call_tokens": [
            {"total_tokens": 100},
            {"total_tokens": 100},
            {"total_tokens": 100},
        ],
    }
    dummy_file.write_text(json.dumps(row_data) + "\n")

    monkeypatch.setattr(
        "sys.argv",
        [
            "verify_run.py",
            "--results-file",
            str(dummy_file),
            "--eval-file",
            str(eval_file),
            "--expect-retries-override",
            "0",
        ],
    )
    from scripts.verify_run import verify
    # verify() should complete without raising
    verify()


def test_incident_title_cache_transient_error_retry(monkeypatch):
    """
    Verify get_incident_title does not permanently set cache to {} on transient DB error,
    and successfully populates the cache on subsequent call when DB succeeds.
    """
    import services.agent as agent_mod
    monkeypatch.setattr(agent_mod, "_INCIDENT_TITLE_CACHE", None)

    call_count = 0

    class FakeIncident:
        def __init__(self, id, title):
            self.id = id
            self.title = title

    class FakeSession:
        def query(self, *args):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise RuntimeError("Transient DB connection drop")
            return FakeQuery()

        def close(self):
            pass

    class FakeQuery:
        def all(self):
            return [FakeIncident("inc-uuid-123", "Database failover incident")]

    monkeypatch.setattr("services.agent.SessionLocal", lambda: FakeSession())

    # Call 1: DB fails -> returns raw incident_id, does NOT set cache to {}
    res1 = agent_mod.get_incident_title("inc-uuid-123")
    assert res1 == "inc-uuid-123"
    assert agent_mod._INCIDENT_TITLE_CACHE is None

    # Call 2: DB succeeds -> retries query, populates cache, returns resolved title
    res2 = agent_mod.get_incident_title("inc-uuid-123")
    assert res2 == "Database failover incident"
    assert agent_mod._INCIDENT_TITLE_CACHE is not None


