"""
tests/test_investigate_endpoint.py — Unit tests for the SSE investigation endpoint with a stubbed graph.
No external network, no LLM API calls, and no database queries.
"""
import asyncio
import json
import time
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from main import app
import routers.investigate as investigate_module


class StubGraph:
    """Stubbed LangGraph object producing deterministic test steps."""

    def __init__(self, steps=None, raise_exc=None, delay=0.0):
        self.steps = steps or []
        self.raise_exc = raise_exc
        self.delay = delay

    def stream(self, initial_state: Dict[str, Any]):
        if self.delay > 0:
            time.sleep(self.delay)
        if self.raise_exc:
            raise self.raise_exc
        for step in self.steps:
            yield step


def test_endpoint_event_order_and_blank_line_framing(monkeypatch):
    """
    Asserts:
    1. Event order: node_start -> node_end for each node, then final.
    2. Blank-line framing: events are delimited by double newlines (\n\n).
    """
    stub_steps = [
        {"precheck": {}},
        {"retrieve": {"candidates": [{"incident_id": "ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd"}]}},
        {"confidence": {"confidence": "HIGH"}},
        {"generate": {
            "answer": "Idempotency bug caused double charge [incident: ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd].",
            "abstained": False,
        }},
    ]
    stub_graph = StubGraph(steps=stub_steps)
    monkeypatch.setattr(investigate_module, "build_graph", lambda: stub_graph)
    monkeypatch.setattr(investigate_module, "get_incident_title", lambda nid: "Redis connection exhaustion")

    with TestClient(app) as client:
        response = client.post("/api/investigate/stream", json={"query": "charged twice"})
        assert response.status_code == 200
        assert "text/event-stream" in response.headers["content-type"]

        raw_body = response.text
        # Assert blank-line framing: the raw body must contain double newlines separating SSE blocks
        assert raw_body.endswith("\n\n"), "SSE body must terminate with a blank line"
        raw_blocks = raw_body.strip().split("\n\n")

        # Parse raw events
        parsed_events = []
        for block in raw_blocks:
            lines = block.strip().splitlines()
            event_type = None
            data = None
            for line in lines:
                if line.startswith("event: "):
                    event_type = line[len("event: "):].strip()
                elif line.startswith("data: "):
                    data = json.loads(line[len("data: "):].strip())
            parsed_events.append((event_type, data))

        # Expected event order
        expected_order = [
            ("node_start", "precheck"),
            ("node_end", "precheck"),
            ("node_start", "retrieve"),
            ("node_end", "retrieve"),
            ("node_start", "confidence"),
            ("node_end", "confidence"),
            ("node_start", "generate"),
            ("node_end", "generate"),
            ("final", None),
        ]

        assert len(parsed_events) == len(expected_order)
        for (actual_type, actual_data), (exp_type, exp_node) in zip(parsed_events, expected_order):
            assert actual_type == exp_type
            if exp_node:
                assert actual_data["node"] == exp_node

        final_data = parsed_events[-1][1]
        assert final_data["terminal_state"] == "answer"
        assert final_data["citations"] == [{"id": "ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd", "title": "Redis connection exhaustion"}]
        assert final_data["caveat"] == "Cited from retrieved postmortems (not independently verified)"


def test_endpoint_error_event_on_exception(monkeypatch):
    """Asserts that an unhandled exception in graph execution yields an SSE error event."""
    stub_graph = StubGraph(raise_exc=RuntimeError("Graph node execution crashed"))
    monkeypatch.setattr(investigate_module, "build_graph", lambda: stub_graph)

    with TestClient(app) as client:
        response = client.post("/api/investigate/stream", json={"query": "test crash"})
        assert response.status_code == 200

        raw_body = response.text
        assert raw_body.endswith("\n\n")
        assert "event: error\n" in raw_body
        assert "Graph node execution crashed" in raw_body


def test_endpoint_timeout_error_event(monkeypatch):
    """Asserts that exceeding TIMEOUT_SECONDS emits an SSE timeout error event."""
    monkeypatch.setattr(investigate_module, "TIMEOUT_SECONDS", 0.05)
    stub_graph = StubGraph(delay=0.2)
    monkeypatch.setattr(investigate_module, "build_graph", lambda: stub_graph)

    with TestClient(app) as client:
        response = client.post("/api/investigate/stream", json={"query": "test timeout"})
        assert response.status_code == 200

        raw_body = response.text
        assert raw_body.endswith("\n\n")
        assert "event: error\n" in raw_body
        assert "timed out after" in raw_body


def test_endpoint_error_when_lock_held():
    """Asserts that when the server investigation lock is held, a 409/error event is yielded."""
    with TestClient(app) as client:
        # Acquire the lock to simulate an active investigation running
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(investigate_module._investigation_lock.acquire())
            assert investigate_module._investigation_lock.locked()

            response = client.post("/api/investigate/stream", json={"query": "concurrent request"})
            assert response.status_code == 200

            raw_body = response.text
            assert raw_body.endswith("\n\n")
            assert "event: error\n" in raw_body
            assert "Another investigation is currently running" in raw_body
        finally:
            investigate_module._investigation_lock.release()
            loop.close()


def test_per_step_token_and_latency_attribution(monkeypatch):
    """
    Asserts that token and latency numbers are attributed to the step that generated them,
    even when the worker thread runs ahead and queues subsequent steps before the consumer dequeues.
    """
    import services.llm as llm

    fake_log = []
    monkeypatch.setattr(llm, "get_call_token_log", lambda: list(fake_log))

    class TokenGeneratingStubGraph:
        def stream(self, initial_state):
            # Step 1: precheck adds 399 tokens, takes 50ms
            time.sleep(0.05)
            fake_log.append({"total_tokens": 399, "prompt_tokens": 250, "completion_tokens": 149})
            yield {"precheck": {}}

            # Step 2: retrieve adds 0 tokens, takes 60ms
            time.sleep(0.06)
            yield {"retrieve": {"candidates": [{"incident_id": "ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd", "chunk_id": "c1"}]}}

            # Step 3: confidence adds 1029 tokens, takes 40ms
            time.sleep(0.04)
            fake_log.append({"total_tokens": 1029, "prompt_tokens": 700, "completion_tokens": 329})
            yield {"confidence": {"confidence": "HIGH"}}

            # Step 4: generate adds 992 tokens, takes 40ms
            time.sleep(0.04)
            fake_log.append({"total_tokens": 992, "prompt_tokens": 600, "completion_tokens": 392})
            yield {"generate": {"answer": "Root cause was Redis [incident: ec71ebf1-d7a9-4f9f-a784-f66149e2c1dd].", "abstained": False}}

    monkeypatch.setattr(investigate_module, "build_graph", lambda: TokenGeneratingStubGraph())
    monkeypatch.setattr(investigate_module, "get_incident_title", lambda nid: "Redis fail-open")

    with TestClient(app) as client:
        response = client.post("/api/investigate/stream", json={"query": "test attribution"})
        assert response.status_code == 200

        raw_blocks = response.text.strip().split("\n\n")
        events = []
        for block in raw_blocks:
            lines = block.strip().splitlines()
            event_type = None
            data = None
            for line in lines:
                if line.startswith("event: "):
                    event_type = line[len("event: "):].strip()
                elif line.startswith("data: "):
                    data = json.loads(line[len("data: "):].strip())
            events.append((event_type, data))

        node_ends = {data["node"]: data for event_type, data in events if event_type == "node_end"}

        # Verify each node received its own tokens strictly
        assert node_ends["precheck"]["tokens"] == 399
        assert node_ends["retrieve"]["tokens"] == 0          # Retrieval MUST be 0, not polluted by confidence
        assert node_ends["confidence"]["tokens"] == 1029     # Confidence MUST have its 1029 tokens
        assert node_ends["generate"]["tokens"] == 992

        # Verify latencies are not collapsed to zero
        assert node_ends["precheck"]["latency_ms"] >= 40
        assert node_ends["retrieve"]["latency_ms"] >= 40
        assert node_ends["confidence"]["latency_ms"] >= 30
        assert node_ends["generate"]["latency_ms"] >= 30

        final_event = [data for event_type, data in events if event_type == "final"][0]
        assert final_event["total_tokens"] == (399 + 0 + 1029 + 992)
