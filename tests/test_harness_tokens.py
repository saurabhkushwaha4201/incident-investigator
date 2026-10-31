"""
tests/test_harness_tokens.py — Synthetic tests for Phase 3 harness token accounting and error logging (no API calls).

This test suite is purely synthetic. It uses monkeypatching to simulate graph execution and token logs
without making any external network requests or LLM API calls.
"""
import json
import sys
import pytest

from scripts.run_eval_phase3_paced import run


class FakeScoringGraphSuccess:
    def __init__(self, token_log_list):
        self.token_log_list = token_log_list

    def stream(self, initial_state):
        # 1. precheck step (simulates precheck call logging tokens, but not abstaining)
        self.token_log_list.append({
            "model": "test-model",
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "reasoning_tokens": 0,
            "total_tokens": 120,
            "call_type": "precheck",
        })
        yield {"precheck": {"abstained": False}}

        # 2. rewrite step
        yield {"rewrite": {"rewritten_query": "synthetic rewritten query"}}

        # 3. retrieve step
        yield {
            "retrieve": {
                "candidates": [
                    {
                        "chunk_id": "chunk_001",
                        "incident_id": "inc_001",
                        "reranker_score": 0.85,
                        "chunk_text": "Sample text for chunk 001",
                    }
                ],
                "retry_count": 0,
            }
        }

        # 4. confidence step (simulates confidence check logging tokens, returning LOW)
        self.token_log_list.append({
            "model": "test-model",
            "prompt_tokens": 200,
            "completion_tokens": 40,
            "reasoning_tokens": 0,
            "total_tokens": 240,
            "call_type": "confidence",
        })
        yield {"confidence": {"confidence": "LOW"}}

        # 5. abstain step (simulates abstain node logging tokens, resolving to abstain)
        self.token_log_list.append({
            "model": "test-model",
            "prompt_tokens": 150,
            "completion_tokens": 30,
            "reasoning_tokens": 0,
            "total_tokens": 180,
            "call_type": "abstain",
        })
        yield {
            "abstain": {
                "abstained": True,
                "answer": "Insufficient information to answer this query from the provided postmortems.",
                "abstain_reasoning": "synthetic abstain reason",
            }
        }


class FakeScoringGraphFailure:
    def stream(self, initial_state):
        raise ValueError("Synthetic stream execution failure")


def test_harness_tokens_abstain_row_contains_precheck_and_confidence(tmp_path, monkeypatch):
    """
    Synthetic test verifying that an abstain row's per_call_tokens contains both the precheck
    and confidence calls along with the abstain call.
    """
    eval_file = tmp_path / "test_eval.json"
    eval_data = [{"id": "eval_synth_001", "query": "Synthetic outage query"}]
    eval_file.write_text(json.dumps(eval_data), encoding="utf-8")

    out_file = tmp_path / "test_out.jsonl"

    fake_token_log = []

    monkeypatch.setattr(
        "scripts.run_eval_phase3_paced.build_scoring_graph",
        lambda: FakeScoringGraphSuccess(fake_token_log),
    )
    monkeypatch.setattr(
        "scripts.run_eval_phase3_paced.get_call_token_log",
        lambda: list(fake_token_log),
    )
    monkeypatch.setattr(
        "scripts.run_eval_phase3_paced.clear_call_token_log",
        lambda: fake_token_log.clear(),
    )
    monkeypatch.setenv("EVAL_PACE_SLEEP", "0")

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_eval_phase3_paced.py",
            "--eval-file",
            str(eval_file),
            "--output-file",
            str(out_file),
            "--max-retries",
            "0",
            "--mode",
            "live",
        ],
    )

    run()

    assert out_file.exists(), "Output file was not created"
    lines = [json.loads(line) for line in out_file.read_text(encoding="utf-8").strip().splitlines()]
    assert len(lines) == 1, f"Expected 1 output row, got {len(lines)}"

    row = lines[0]
    assert row["eval_id"] == "eval_synth_001"
    assert row["action"] == "abstain"
    assert row["abstain_node_called"] is True

    per_call_tokens = row.get("per_call_tokens", [])
    call_types = [c.get("call_type") for c in per_call_tokens]

    assert "precheck" in call_types, f"precheck call missing from per_call_tokens: {per_call_tokens}"
    assert "confidence" in call_types, f"confidence call missing from per_call_tokens: {per_call_tokens}"
    assert "abstain" in call_types, f"abstain call missing from per_call_tokens: {per_call_tokens}"
    assert len(per_call_tokens) == 3, f"Expected 3 token calls, got {len(per_call_tokens)}"


def test_harness_stream_exception_records_error_and_error_type(tmp_path, monkeypatch):
    """
    Synthetic test verifying that an unhandled exception during graph stream execution records
    'error' (repr(e)) and 'error_type' (type(e).__name__) on the resulting error row.
    """
    eval_file = tmp_path / "test_eval_fail.json"
    eval_data = [{"id": "eval_synth_err", "query": "Synthetic query causing failure"}]
    eval_file.write_text(json.dumps(eval_data), encoding="utf-8")

    out_file = tmp_path / "test_out_fail.jsonl"

    fake_token_log = []

    monkeypatch.setattr(
        "scripts.run_eval_phase3_paced.build_scoring_graph",
        lambda: FakeScoringGraphFailure(),
    )
    monkeypatch.setattr(
        "scripts.run_eval_phase3_paced.get_call_token_log",
        lambda: list(fake_token_log),
    )
    monkeypatch.setattr(
        "scripts.run_eval_phase3_paced.clear_call_token_log",
        lambda: fake_token_log.clear(),
    )
    monkeypatch.setenv("EVAL_PACE_SLEEP", "0")

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_eval_phase3_paced.py",
            "--eval-file",
            str(eval_file),
            "--output-file",
            str(out_file),
            "--max-retries",
            "0",
            "--mode",
            "live",
        ],
    )

    run()

    assert out_file.exists(), "Output file was not created"
    lines = [json.loads(line) for line in out_file.read_text(encoding="utf-8").strip().splitlines()]
    assert len(lines) == 1, f"Expected 1 output row, got {len(lines)}"

    row = lines[0]
    assert row["eval_id"] == "eval_synth_err"
    assert row["action"] == "error"
    assert row["api_failed"] is True
    assert "error" in row, "Key 'error' missing from error row"
    assert "error_type" in row, "Key 'error_type' missing from error row"
    assert row["error"] == repr(ValueError("Synthetic stream execution failure"))
    assert row["error_type"] == "ValueError"

