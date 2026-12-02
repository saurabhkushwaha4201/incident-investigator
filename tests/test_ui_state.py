"""
tests/test_ui_state.py — Pure unit tests for classify_terminal across all five terminal states.
Uses real evaluation rows loaded from results/ files for G04, F09, eval_033, G05, and G02.
No database, no network, and no LLM API calls.
"""
import json
from pathlib import Path

from services.ui_state import classify_terminal

RESULTS_DIR = Path(__file__).resolve().parent.parent / "results"


def _load_result_row(filename: str, eval_id: str) -> dict:
    filepath = RESULTS_DIR / filename
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                data = json.loads(line)
                if data.get("eval_id") == eval_id:
                    return data
    raise ValueError(f"Eval row {eval_id} not found in {filename}")


def test_classify_precheck_rejected_from_results():
    """G04 from phase3b_armB.jsonl: rejected by precheck before retrieval."""
    row = _load_result_row("phase3b_armB.jsonl", "G04")
    assert classify_terminal(row) == "precheck_rejected"


def test_classify_low_confidence_list_from_results():
    """F09 from phase3b_armB.jsonl: LOW confidence routed to Option B candidate list."""
    row = _load_result_row("phase3b_armB.jsonl", "F09")
    assert classify_terminal(row) == "low_confidence_list"


def test_classify_answer_insufficient_from_results():
    """eval_033 from phase3b_armB.jsonl: answer states Insufficient evidence while citing incidents."""
    row = _load_result_row("phase3b_armB.jsonl", "eval_033")
    assert classify_terminal(row) == "answer_insufficient"


def test_classify_refusal_from_gate_results():
    """G05 from phase3b_armB.jsonl: abstained by confidence gate after retrieval."""
    row = _load_result_row("phase3b_armB.jsonl", "G05")
    assert classify_terminal(row) == "refusal"


def test_classify_refusal_from_validator_results():
    """G06 from phase3b_armC.jsonl: refused by citation validator."""
    row = _load_result_row("phase3b_armC.jsonl", "G06")
    assert classify_terminal(row) == "refusal"


def test_classify_cited_answer_from_results():
    """G02 from phase3b_armB.jsonl: cited answer citing retrieved postmortems."""
    row = _load_result_row("phase3b_armB.jsonl", "G02")
    assert classify_terminal(row) == "answer"


def test_classify_live_agent_state_dict():
    """Test classify_terminal on in-memory AgentState dictionaries during streaming."""
    live_answer_state = {
        "query": "Users were charged twice for the same order",
        "abstained": False,
        "answer": "The double billing was caused by Redis connection pool exhaustion [incident: ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd].",
        "candidates": [{"incident_id": "ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd"}],
        "low_confidence": False,
    }
    assert classify_terminal(live_answer_state) == "answer"


def test_classify_structured_flags_override_text_prefixes():
    """Structured flags (precheck_rejected, insufficient_evidence) classify cleanly without prefix matching."""
    assert classify_terminal({
        "abstained": True,
        "precheck_rejected": True,
        "answer": "Custom vague query message",
        "candidates": [{"incident_id": "dummy"}],
        "confidence": "HIGH",
    }) == "precheck_rejected"

    assert classify_terminal({
        "abstained": True,
        "insufficient_evidence": True,
        "answer": "Cited related event [incident: ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd] before noting insufficient evidence mid-text.",
    }) == "answer_insufficient"

    # Validator refusal (abstained=True, insufficient_evidence=False) must still stay 'refusal'
    assert classify_terminal({
        "abstained": True,
        "insufficient_evidence": False,
        "answer": "Insufficient evidence in the incident database to answer this query.",
        "candidates": [{"incident_id": "dummy"}],
        "confidence": "HIGH",
    }) == "refusal"


def test_classify_mid_text_insufficient_evidence_legacy_state():
    """Mid-text 'insufficient evidence' in legacy un-abstained state classifies as answer_insufficient."""
    legacy_eval_001_shape = {
        "abstained": False,
        "answer": (
            "Primary hypothesis [incident: ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd]. "
            "Insufficient evidence to determine which of these caused the current double-charge reports."
        ),
        "candidates": [{"incident_id": "ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd"}],
        "confidence": "HIGH",
    }
    assert classify_terminal(legacy_eval_001_shape) == "answer_insufficient"
