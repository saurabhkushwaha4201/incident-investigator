"""
routers/investigate.py — Server-Sent Events (SSE) investigation endpoint for Phase 3.5 UI.
"""
import asyncio
import json
import logging
import queue
import re
import threading
import time
from typing import AsyncGenerator, Dict, Any, List

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

import services.llm as llm
from services.agent import AgentState, build_graph, get_incident_title
from services.ui_state import classify_terminal
from services.utils import norm_id

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/investigate", tags=["investigate"])

# Server-level concurrency lock (one active investigation per server process)
_investigation_lock = asyncio.Lock()

TIMEOUT_SECONDS = 30.0


class InvestigateRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500, description="Incident description or query")


def _run_graph_worker(
    graph,
    initial_state_dict: Dict[str, Any],
    event_queue: queue.Queue,
    cancel_event: threading.Event,
):
    """Run synchronous graph.stream() in a separate worker thread."""
    try:
        for step in graph.stream(initial_state_dict):
            step_time = time.time()
            token_log_len = len(llm.get_call_token_log())
            if cancel_event.is_set():
                return
            event_queue.put(("step", (step, step_time, token_log_len)))
        if not cancel_event.is_set():
            event_queue.put(("done", None))
    except Exception as e:
        if not cancel_event.is_set():
            event_queue.put(("error", e))


async def generate_investigation_events(query: str) -> AsyncGenerator[str, None]:
    """Execute LangGraph agent in a background thread, yielding real-time SSE events."""
    if _investigation_lock.locked():
        err_payload = {
            "error": "Another investigation is currently running. Please wait for it to complete.",
            "is_rate_limit": False,
        }
        yield f"event: error\ndata: {json.dumps(err_payload)}\n\n"
        return

    async with _investigation_lock:
        start_time = time.time()
        trace: List[Dict[str, Any]] = []
        total_tokens = 0
        current_state: Dict[str, Any] = {}
        cancel_event = threading.Event()
        event_queue: queue.Queue = queue.Queue()
        worker_thread: threading.Thread | None = None

        try:
            # retries=0 by default when MAX_RETRIES_OVERRIDE is unset
            graph = build_graph()
            initial_state = AgentState(query=query)
            current_state = dict(initial_state.model_dump())

            # Per-request token baseline
            token_log_idx = len(llm.get_call_token_log())

            # Worker queue to decouple synchronous execution from asyncio event loop
            worker_thread = threading.Thread(
                target=_run_graph_worker,
                args=(graph, initial_state.model_dump(), event_queue, cancel_event),
                daemon=True,
            )
            worker_thread.start()

            loop = asyncio.get_running_loop()

            while True:
                remaining_time = TIMEOUT_SECONDS - (time.time() - start_time)
                if remaining_time <= 0:
                    raise asyncio.TimeoutError(f"Investigation timed out after {int(TIMEOUT_SECONDS)} seconds.")

                # Non-blocking read from thread queue via run_in_executor
                try:
                    msg_type, payload = await asyncio.wait_for(
                        loop.run_in_executor(None, event_queue.get),
                        timeout=remaining_time,
                    )
                except asyncio.TimeoutError:
                    raise asyncio.TimeoutError(f"Investigation timed out after {int(TIMEOUT_SECONDS)} seconds.")

                if msg_type in ("done", "cancel"):
                    break
                elif msg_type == "error":
                    raise payload
                elif msg_type == "step":
                    step, step_time, step_token_len = payload
                    node_name = list(step.keys())[0]
                    node_state = step[node_name]
                    if node_state and isinstance(node_state, dict):
                        current_state.update(node_state)

                    # Compute tokens strictly from worker snapshot at step completion
                    current_tokens_log = llm.get_call_token_log()
                    step_call_tokens = current_tokens_log[token_log_idx:step_token_len]
                    step_tokens = sum(t.get("total_tokens", 0) for t in step_call_tokens)
                    token_log_idx = step_token_len
                    total_tokens += step_tokens

                    # Compute step latency strictly from worker timestamp at step completion
                    step_latency_ms = int((step_time - start_time) * 1000)
                    if trace:
                        prior_time = sum(t["latency_ms"] for t in trace)
                        step_latency_ms = max(0, step_latency_ms - prior_time)

                    trace.append({
                        "node": node_name,
                        "latency_ms": step_latency_ms,
                        "tokens": step_tokens,
                    })

                    # Emit node_start only from observed steps
                    yield f"event: node_start\ndata: {json.dumps({'node': node_name})}\n\n"
                    # Emit node_end with duration and tokens
                    yield f"event: node_end\ndata: {json.dumps({'node': node_name, 'latency_ms': step_latency_ms, 'tokens': step_tokens})}\n\n"

            # Compute terminal state using pure classifier
            terminal_state = classify_terminal(current_state)

            # Resolve cited incident titles with norm_id and fallback to "unknown"
            answer_text = current_state.get("answer") or ""
            raw_cits = re.findall(r"\[incident:\s*([^\]]+)\]", answer_text, flags=re.IGNORECASE)
            cited_incidents = []
            seen_cids = set()

            for c in raw_cits:
                nid = norm_id(c).strip().lower().replace('\u2011', '-')
                if nid and nid not in seen_cids:
                    seen_cids.add(nid)
                    title = get_incident_title(nid)
                    if not title or title.strip() == nid or title.strip().lower() == "none":
                        title = "unknown"
                    cited_incidents.append({"id": nid, "title": title})

            # For low_confidence_list, provide candidate postmortem titles
            if not cited_incidents and terminal_state == "low_confidence_list":
                for cand in current_state.get("candidates", [])[:5]:
                    raw_id = cand.get("incident_id", "")
                    nid = norm_id(raw_id).strip().lower().replace('\u2011', '-')
                    if nid and nid not in seen_cids:
                        seen_cids.add(nid)
                        title = get_incident_title(nid) or cand.get("incident_title")
                        if not title or title.strip() == nid or title.strip().lower() == "none":
                            title = "unknown"
                        cited_incidents.append({"id": nid, "title": title})

            total_latency_ms = int((time.time() - start_time) * 1000)

            # Caveat applies to both 'answer' and 'answer_insufficient'
            needs_caveat = terminal_state in ("answer", "answer_insufficient")
            caveat_text = "Cited from retrieved postmortems (not independently verified)" if needs_caveat else None

            final_data = {
                "terminal_state": terminal_state,
                "answer": answer_text,
                "raw_answer": current_state.get("raw_answer"),
                "confidence": current_state.get("confidence", ""),
                "abstained": current_state.get("abstained", False),
                "citations": cited_incidents,
                "total_tokens": total_tokens,
                "total_latency_ms": total_latency_ms,
                "trace": trace,
                "caveat": caveat_text,
            }

            yield f"event: final\ndata: {json.dumps(final_data, ensure_ascii=False)}\n\n"

        except asyncio.TimeoutError as te:
            cancel_event.set()
            event_queue.put(("cancel", None))
            if worker_thread and worker_thread.is_alive():
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, worker_thread.join, 1.0)
            logger.warning(f"Investigation timed out: {te}")
            err_payload = {
                "error": str(te),
                "is_rate_limit": False,
            }
            yield f"event: error\ndata: {json.dumps(err_payload)}\n\n"

        except Exception as e:
            cancel_event.set()
            event_queue.put(("cancel", None))
            if worker_thread and worker_thread.is_alive():
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, worker_thread.join, 1.0)
            logger.exception("Error executing investigation stream")
            err_str = str(e)
            is_rate_limit = (
                "rate_limit" in err_str.lower()
                or "429" in err_str
                or "tokens per day" in err_str.lower()
            )
            err_payload = {
                "error": "Rate limit exceeded on Groq API. Please wait a minute before retrying." if is_rate_limit else err_str,
                "is_rate_limit": is_rate_limit,
            }
            yield f"event: error\ndata: {json.dumps(err_payload)}\n\n"

        finally:
            cancel_event.set()
            event_queue.put(("cancel", None))


@router.post("/stream")
async def stream_investigate(request: InvestigateRequest):
    """
    Server-Sent Events endpoint streaming the agentic investigation pipeline.
    Emits:
      - node_start: {"node": "<name>"}
      - node_end:   {"node": "<name>", "latency_ms": int, "tokens": int}
      - final:      {"terminal_state": "<state>", "answer": "...", "citations": [...], ...}
      - error:      {"error": "...", "is_rate_limit": bool}
    """
    return StreamingResponse(
        generate_investigation_events(request.query),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
