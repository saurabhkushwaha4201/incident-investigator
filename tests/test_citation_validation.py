"""
tests/test_citation_validation.py - Unit tests for Phase 3b citation validation and refusal in generate_node.

Covers:
1. Valid citation passes validation and generate_node returns the answer.
2. No citation refuses: generate_node returns fixed refusal with abstained=True.
3. Citation of an unretrieved ID refuses: generate_node returns fixed refusal with abstained=True.
4. Mixed valid and unretrieved IDs refuses: generate_node returns fixed refusal with abstained=True.
5. Real out-of-corpus answer format check (eval_034 from final_ooc_answers.jsonl):
   Demonstrates that prose citation format '(see incident <id>)' fails bracket validation.
6. Near-miss cited ID check: A cited ID differing by just one character from a candidate ID must fail.
"""
import os
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
import json
import pytest
from unittest.mock import MagicMock

from services.agent import AgentState, generate_node, validate_citations

CAND_ID_1 = "5ce43e05-aa20-430c-9542-bb58e9b2b755"
CAND_ID_2 = "90adb0fe-089c-4895-8361-87bbd75203bc"
UNRETRIEVED_ID = "00000000-0000-0000-0000-000000000000"

SAMPLE_CANDIDATES = [
    {"incident_id": CAND_ID_1, "chunk_id": "c1", "chunk_text": "Clock skew postmortem"},
    {"incident_id": CAND_ID_2, "chunk_id": "c2", "chunk_text": "Rate limiting postmortem"},
]


def test_valid_citation_passes(monkeypatch):
    """Answer with valid [incident: <id>] passes validation and generate_node returns answer."""
    answer_text = f"The root cause was NTP drift, see [incident: {CAND_ID_1}]."
    monkeypatch.setattr("services.agent.generate", lambda *args, **kwargs: answer_text)

    is_valid, cited = validate_citations(answer_text, SAMPLE_CANDIDATES)
    assert is_valid is True
    assert cited == [CAND_ID_1]

    state = AgentState(query="test query", candidates=SAMPLE_CANDIDATES)
    result = generate_node(state)
    assert result.get("answer") == answer_text
    assert result.get("abstained") is not True


def test_no_citation_refuses(monkeypatch):
    """Answer with no citations fails validation and returns fixed refusal with abstained=True."""
    answer_text = "The issue appears to be clock skew on authentication servers."
    monkeypatch.setattr("services.agent.generate", lambda *args, **kwargs: answer_text)

    is_valid, cited = validate_citations(answer_text, SAMPLE_CANDIDATES)
    assert is_valid is False
    assert cited == []

    state = AgentState(query="test query", candidates=SAMPLE_CANDIDATES)
    result = generate_node(state)
    assert result["answer"] == "Insufficient evidence in the incident database to answer this query."
    assert result["abstained"] is True


def test_unretrieved_id_citation_refuses(monkeypatch):
    """Answer citing an ID not in retrieved candidates fails validation and returns refusal."""
    answer_text = f"Based on [incident: {UNRETRIEVED_ID}], the database was unavailable."
    monkeypatch.setattr("services.agent.generate", lambda *args, **kwargs: answer_text)

    is_valid, cited = validate_citations(answer_text, SAMPLE_CANDIDATES)
    assert is_valid is False
    assert cited == [UNRETRIEVED_ID]

    state = AgentState(query="test query", candidates=SAMPLE_CANDIDATES)
    result = generate_node(state)
    assert result["answer"] == "Insufficient evidence in the incident database to answer this query."
    assert result["abstained"] is True


def test_mixed_valid_and_unretrieved_citations_refuses(monkeypatch):
    """Answer citing both a valid candidate ID and an unretrieved ID fails validation and returns refusal."""
    answer_text = f"See [incident: {CAND_ID_1}] and also [incident: {UNRETRIEVED_ID}]."
    monkeypatch.setattr("services.agent.generate", lambda *args, **kwargs: answer_text)

    is_valid, cited = validate_citations(answer_text, SAMPLE_CANDIDATES)
    assert is_valid is False
    assert CAND_ID_1 in cited
    assert UNRETRIEVED_ID in cited

    state = AgentState(query="test query", candidates=SAMPLE_CANDIDATES)
    result = generate_node(state)
    assert result["answer"] == "Insufficient evidence in the incident database to answer this query."
    assert result["abstained"] is True


def test_real_ooc_answer_prose_citation_fails_bracket_validation():
    """
    Shows real generated output from final_ooc_answers.jsonl (eval_034).
    Verifies that prose citation '(see incident 5ce43e05-aa20...)' without brackets
    fails validate_citations, confirming that prompt alignment is necessary before
    the validator can accept genuine answers.
    """
    with open("results/final_ooc_answers.jsonl", "r", encoding="utf-8") as f:
        rows = [json.loads(line) for line in f]

    eval_034_row = next(r for r in rows if r["eval_id"] == "eval_034")
    real_answer = eval_034_row["answer_text"]

    # Confirm the real answer contains the prose citation
    assert "see incident 5ce43e05" in real_answer

    # Candidates containing the cited incident
    candidates = [{"incident_id": CAND_ID_1, "chunk_id": "c1", "chunk_text": "sample"}]

    is_valid, cited = validate_citations(real_answer, candidates)
    # Fails because brackets [incident: <id>] are missing in the generated prose
    assert is_valid is False
    assert cited == []


def test_near_miss_one_character_difference_fails(monkeypatch):
    """A cited ID that differs from a retrieved candidate ID by just one character must fail."""
    # Last character changed from '5' to '6'
    off_by_one_id = "5ce43e05-aa20-430c-9542-bb58e9b2b756"
    assert off_by_one_id != CAND_ID_1

    answer_text = f"Based on [incident: {off_by_one_id}], the clock was skewed."
    monkeypatch.setattr("services.agent.generate", lambda *args, **kwargs: answer_text)

    is_valid, cited = validate_citations(answer_text, SAMPLE_CANDIDATES)
    assert is_valid is False
    assert cited == [off_by_one_id]

    state = AgentState(query="test query", candidates=SAMPLE_CANDIDATES)
    result = generate_node(state)
    assert result["answer"] == "Insufficient evidence in the incident database to answer this query."
    assert result["abstained"] is True



def test_prefix_only_citation_fails(monkeypatch):
    """A cited ID that is only the 8-character prefix of a candidate UUID must fail."""
    prefix_id = CAND_ID_1[:8]  # "5ce43e05"
    answer_text = f"Based on [incident: {prefix_id}], the clock was skewed."
    monkeypatch.setattr("services.agent.generate", lambda *args, **kwargs: answer_text)

    is_valid, cited = validate_citations(answer_text, SAMPLE_CANDIDATES)
    assert is_valid is False
    assert cited == [prefix_id]

    state = AgentState(query="test query", candidates=SAMPLE_CANDIDATES)
    result = generate_node(state)
    assert result["answer"] == "Insufficient evidence in the incident database to answer this query."
    assert result["abstained"] is True


def test_generate_node_passes_temperature_zero(monkeypatch):
    """Verify generate_node explicitly passes temperature=0.0 to generate()."""
    passed_kwargs = {}

    def mock_generate(*args, **kwargs):
        passed_kwargs.update(kwargs)
        return f"[incident: {CAND_ID_1}] Grounded answer."

    monkeypatch.setattr("services.agent.generate", mock_generate)
    state = AgentState(query="test query", candidates=SAMPLE_CANDIDATES)
    generate_node(state)

    assert "temperature" in passed_kwargs
    assert passed_kwargs["temperature"] == 0.0


def test_mid_text_insufficient_evidence_with_valid_citations_sets_abstained(monkeypatch):
    """Valid citations combined with mid-text 'insufficient evidence' sets abstained=True and insufficient_evidence=True."""
    from services.ui_state import classify_terminal

    answer_text = (
        f"Related history [incident: {CAND_ID_1}]. "
        "Insufficient evidence to confirm whether this caused the current outage."
    )
    monkeypatch.setattr("services.agent.generate", lambda *args, **kwargs: answer_text)

    state = AgentState(query="test query", candidates=SAMPLE_CANDIDATES)
    result = generate_node(state)

    assert result["raw_answer"] == answer_text
    assert result["answer"] == answer_text
    assert result["abstained"] is True
    assert result["insufficient_evidence"] is True
    assert classify_terminal(result) == "answer_insufficient"
    assert classify_terminal({**state.model_dump(), **result}) == "answer_insufficient"
