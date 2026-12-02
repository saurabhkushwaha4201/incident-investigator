"""
services/agent.py — LangGraph orchestration for Phase 3 Agentic Loop.

Implements the flow:
  Query -> Rewrite -> Retrieve -> Confidence Check -> (Generate OR Retry OR Abstain)
"""
import logging
import numpy as np
from typing import Optional, List, Dict, Any

logger = logging.getLogger(__name__)
from pydantic import BaseModel, Field

from langgraph.graph import StateGraph, END

from db.database import SessionLocal
from services.bm25_index import BM25Index
from services.embedder import embed_texts
from services.retrieval import retrieve_hybrid
from services.reranker import rerank, rerank_by_summary
from services.llm import (
    rewrite_query,
    check_confidence,
    check_abstain,
    generate,
    build_query_prompt,
    Role
)

import os
import re

MAX_RETRIES_DEFAULT = 0

def get_max_retries() -> int:
    override = os.getenv("MAX_RETRIES_OVERRIDE")
    if override is not None:
        try:
            return int(override)
        except ValueError:
            pass
    return MAX_RETRIES_DEFAULT

MAX_RETRIES = MAX_RETRIES_DEFAULT


def is_guard_enabled() -> bool:
    """Return True when the post-retry ranking guard is enabled (default on)."""
    return os.getenv("ENABLE_GUARD", "1").strip().lower() in ("1", "true", "yes")


def _get_candidate_score(cand: dict) -> float:
    if "reranker_score" in cand:
        return cand["reranker_score"]
    if "score" in cand:
        return cand["score"]
    raise KeyError("Candidate dict missing required score key ('reranker_score' or 'score')")


def apply_ranking_guard(
    attempt0_candidates: list[dict],
    final_candidates: list[dict],
    margin: float = 2.0
) -> list[dict]:
    """
    Applies ranking guard:
    1. The attempt-0 top-1 chunk stays in the top 5.
    2. Any chunk other than attempt-0 top-1 may take rank 1 only if its score is >= attempt-0 top-1 score + margin.
    Raises KeyError if candidate score key is missing.
    """
    if not attempt0_candidates or not final_candidates:
        return [dict(c) for c in final_candidates]

    guarded = [dict(c) for c in final_candidates]
    a0_top1 = dict(attempt0_candidates[0])
    a0_top1_chunk = a0_top1["chunk_id"]
    a0_top1_score = _get_candidate_score(a0_top1)

    r1 = guarded[0]
    r1_chunk = r1["chunk_id"]
    r1_score = _get_candidate_score(r1)

    # Any chunk other than attempt-0 top-1 may take rank 1 only if score >= a0_top1_score + margin
    if r1_chunk != a0_top1_chunk and r1_score < (a0_top1_score + margin):
        # Guard blocks it from rank 1: restore attempt-0 top-1 to rank 1
        existing_idx = next((i for i, c in enumerate(guarded) if c["chunk_id"] == a0_top1_chunk), -1)
        if existing_idx != -1:
            guarded.pop(existing_idx)
            guarded.insert(0, a0_top1)
        else:
            guarded.insert(0, a0_top1)
            guarded = guarded[:5]

    # Attempt-0 top-1 chunk stays in the top 5
    top5_chunks = [c["chunk_id"] for c in guarded[:5]]
    if a0_top1_chunk not in top5_chunks:
        if len(guarded) >= 5:
            guarded[4] = a0_top1
        else:
            guarded.append(a0_top1)

    return guarded[:5]


class AgentState(BaseModel):
    query: str
    rewritten_query: str = ""
    candidates: List[Dict[str, Any]] = Field(default_factory=list)
    attempt0_candidates: List[Dict[str, Any]] = Field(default_factory=list)
    candidates_guard_on: List[Dict[str, Any]] = Field(default_factory=list)
    candidates_guard_off: List[Dict[str, Any]] = Field(default_factory=list)
    confidence: str = ""          # HIGH | MEDIUM | LOW
    retry_count: int = 0
    abstained: bool = False
    answer: Optional[str] = None
    abstain_node_called: bool = False
    abstain_reasoning: Optional[str] = None
    rewrite_raw: Optional[str] = None
    fallback_used: bool = False
    low_confidence: bool = False
    raw_answer: Optional[str] = None
    insufficient_evidence: bool = False
    precheck_rejected: bool = False


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


def rewrite_query_node(state: AgentState) -> dict:
    from services.llm import get_last_rewrite_meta

    if state.rewritten_query == "":
        # Attempt 0: Do NOT rewrite. Use original query to preserve Phase 2 baseline.
        return {"rewritten_query": state.query, "rewrite_raw": None, "fallback_used": False}
    
    new_retry_count = state.retry_count + 1
    
    if new_retry_count == 1:
        rw = rewrite_query(state.query)
        raw, fb = get_last_rewrite_meta()
        return {"rewritten_query": rw, "retry_count": new_retry_count, "rewrite_raw": raw, "fallback_used": fb}
    
    # Retry attempt 2
    retry_rw = rewrite_query(state.query, previous_rewrite=state.rewritten_query)
    raw, fb = get_last_rewrite_meta()
    
    # Guard against retry degeneration (Decision 6)
    orig_vec = embed_texts([state.rewritten_query])[0]
    retry_vec = embed_texts([retry_rw])[0]
    sim = _cosine_similarity(orig_vec, retry_vec)
    
    if sim > 0.95:
        logger.warning(
            "Retry rewrite too similar to original (sim=%.3f) — treating as budget exhausted",
            sim,
        )
        return {"retry_count": get_max_retries(), "rewritten_query": state.rewritten_query, "rewrite_raw": raw, "fallback_used": True}
    
    return {"rewritten_query": retry_rw, "retry_count": new_retry_count, "rewrite_raw": raw, "fallback_used": fb}



def retrieve_node(state: AgentState) -> dict:
    db = SessionLocal()
    try:
        bm25_index = BM25Index(db)
        # Fetch new candidates for the current rewritten query
        # Fallback to state.query if rewritten_query is somehow empty
        search_query = state.rewritten_query.strip() or state.query
        new_candidates = retrieve_hybrid(db, search_query, bm25_index)
        
        # Pool new candidates with any candidates from previous attempts
        pool = {c["chunk_id"]: c for c in state.candidates}
        for c in new_candidates:
            pool[c["chunk_id"]] = c
            
        all_candidates = list(pool.values())
        
        # Stage 1: narrow a large pool to a manageable shortlist using summaries
        if state.retry_count == 0:
            # Bypass summary reranker for Attempt 0 to perfectly match Phase 2 baseline
            shortlist = all_candidates
        else:
            s0 = rerank_by_summary(state.query, all_candidates, top_k=len(all_candidates))
            s1 = rerank_by_summary(state.rewritten_query, all_candidates, top_k=len(all_candidates))
            s0_map = {c['chunk_id']: c['reranker_score'] for c in s0}
            s1_map = {c['chunk_id']: c['reranker_score'] for c in s1}
            for c in all_candidates:
                c['reranker_score'] = max(s0_map.get(c['chunk_id'], -999), s1_map.get(c['chunk_id'], -999))
            all_candidates.sort(key=lambda x: x['reranker_score'], reverse=True)
            shortlist = all_candidates[:20]

        # Stage 2: full-text rerank only the shortlist
        if state.retry_count == 0:
            ranked_pool = rerank(state.query, shortlist, top_k=40)
        else:
            r0 = rerank(state.query, shortlist, top_k=20)
            r1 = rerank(state.rewritten_query, shortlist, top_k=20)
            r0_map = {c['chunk_id']: c['reranker_score'] for c in r0}
            r1_map = {c['chunk_id']: c['reranker_score'] for c in r1}
            for c in shortlist:
                c['reranker_score'] = max(r0_map.get(c['chunk_id'], -999), r1_map.get(c['chunk_id'], -999))
            shortlist.sort(key=lambda x: x['reranker_score'], reverse=True)
            ranked_pool = shortlist
        
        from services.utils import norm_id
        # cap per incident, target top 5
        capped = []
        seen = {}
        for c in ranked_pool:
            inc_id = norm_id(c["incident_id"])
            if seen.get(inc_id, 0) < 2:
                capped.append(c)
                seen[inc_id] = seen.get(inc_id, 0) + 1
            if len(capped) == 5:
                break
        if state.retry_count == 0:
            a0_cands = [dict(c) for c in capped]
            return {
                "candidates": capped,
                "attempt0_candidates": a0_cands,
                "candidates_guard_on": [dict(c) for c in capped],
                "candidates_guard_off": [dict(c) for c in capped],
            }
        else:
            a0_cands = state.attempt0_candidates or []
            cands_off = [dict(c) for c in capped]
            cands_on = apply_ranking_guard(a0_cands, cands_off, margin=2.0)
            selected = cands_on if is_guard_enabled() else cands_off

            return {
                "candidates": selected,
                "candidates_guard_on": cands_on,
                "candidates_guard_off": cands_off,
            }
    finally:
        db.close()


def confidence_check_node(state: AgentState) -> dict:
    top3 = state.candidates[:3]
    cr = check_confidence(state.rewritten_query, top3)
    
    updates = {"confidence": cr.confidence}
    return updates


def validate_citations(answer: str, candidates: list[dict]) -> tuple[bool, list[str]]:
    """
    Validates that an answer explicitly cites at least one retrieved incident using
    the canonical format `[incident: <id>]`.

    Accepts an answer ONLY if:
    1. It contains at least one [incident: <id>].
    2. Every cited ID is in the retrieved candidates' incident_ids.
    3. No cited ID is outside that set.

    Returns:
        (is_valid, list_of_cited_ids)
    """
    if not answer or not candidates:
        return False, []

    from services.utils import norm_id

    raw_citations = re.findall(r"\[incident:\s*([^\]]+)\]", answer, flags=re.IGNORECASE)
    if not raw_citations:
        return False, []

    cited_ids = [c.strip() for c in raw_citations if c.strip()]
    if not cited_ids:
        return False, []

    allowed_ids = set()
    for c in candidates:
        cand_id = c.get("incident_id") or c.get("id")
        if cand_id:
            allowed_ids.add(norm_id(cand_id).strip().lower().replace('\u2011', '-'))

    for cid in cited_ids:
        norm_cid = norm_id(cid).strip().lower().replace('\u2011', '-')
        if norm_cid not in allowed_ids:
            return False, cited_ids

    return True, cited_ids


def generate_node(state: AgentState) -> dict:
    from services.llm import INVESTIGATOR_SYSTEM_PROMPT
    prompt = build_query_prompt(state.query, state.candidates)
    system = INVESTIGATOR_SYSTEM_PROMPT if os.getenv("ENABLE_INVESTIGATOR_SYSTEM_PROMPT", "1") == "1" else None
    answer = generate(prompt, role=Role.RUNTIME, system=system, temperature=0.0)
    if os.getenv("ENABLE_CITATION_VALIDATOR", "1") == "1":
        is_valid, _ = validate_citations(answer, state.candidates)
        if not is_valid:
            return {
                "raw_answer": answer,
                "answer": "Insufficient evidence in the incident database to answer this query.",
                "abstained": True,
                "insufficient_evidence": False,
            }
    if "insufficient evidence" in answer.lower():
        return {
            "raw_answer": answer,
            "answer": answer,
            "abstained": True,
            "insufficient_evidence": True,
        }
    return {"raw_answer": answer, "answer": answer, "insufficient_evidence": False}


_INCIDENT_TITLE_CACHE: Optional[Dict[str, str]] = None


def get_incident_title(incident_id: str) -> str:
    """Lazily resolve and cache incident title by incident_id from the database."""
    global _INCIDENT_TITLE_CACHE
    from services.utils import norm_id
    nid = norm_id(incident_id)
    if _INCIDENT_TITLE_CACHE is None:
        from models.db_models import Incident
        db = SessionLocal()
        try:
            incidents = db.query(Incident.id, Incident.title).all()
            _INCIDENT_TITLE_CACHE = {norm_id(i.id): i.title for i in incidents}
        except Exception:
            # Do not cache failure permanently; return unmapped ID and retry on next call
            return incident_id
        finally:
            db.close()
    return _INCIDENT_TITLE_CACHE.get(nid, incident_id)


def abstain_node(state: AgentState) -> dict:
    top3 = state.candidates[:3]
    # Check if we should genuinely abstain even after retries
    summaries = [c.get("chunk_summary") or c.get("chunk_text", "")[:150] for c in top3]
    ar = check_abstain(state.query, summaries)
    
    if ar.abstain:
        return {
            "abstained": True,
            "answer": "Insufficient information to answer this query from the provided postmortems.",
            "abstain_node_called": True,
            "abstain_reasoning": ar.reasoning,
            "low_confidence": False,
        }
    else:
        # Option B: return deterministic list of retrieved incident titles and summaries, no generate call, no model text
        from services.utils import norm_id
        formatted_cands = []
        seen_incidents = set()
        for c in state.candidates:
            inc_id = norm_id(c.get("incident_id", ""))
            if inc_id in seen_incidents:
                continue
            seen_incidents.add(inc_id)
            title = get_incident_title(inc_id) if inc_id else ""
            if not title or title == inc_id:
                title = c.get("incident_title") or c.get("title") or title or "Unknown"
            raw_summary = c.get("chunk_summary") or ""
            if len(raw_summary.strip()) < 20 and c.get("chunk_text"):
                summary = c.get("chunk_text")[:150] + "..."
            else:
                summary = raw_summary or (c.get("chunk_text", "")[:150] + "...")
            formatted_cands.append(f"{len(formatted_cands) + 1}. {title}: {summary}")
            if len(formatted_cands) == 5:
                break
        titles_summary = "Retrieved candidate incidents (low confidence):\n" + "\n".join(formatted_cands)
        return {
            "answer": titles_summary,
            "abstained": False,
            "abstain_node_called": True,
            "abstain_reasoning": ar.reasoning,
            "low_confidence": True,
        }


PRECHECK_SYSTEM_PROMPT = (
    "You evaluate whether technical queries contain sufficient context to search an incident postmortem database."
)

PRECHECK_USER_TEMPLATE = (
    "Query: {query}\n\n"
    "Determine whether the query above contains enough identifiable information to search for a related system incident.\n\n"
    "Evaluation Criteria:\n"
    "1. Return true if the query describes any concrete observable behavior, user-facing symptom, technical anomaly, operational failure, subsystem, or specific condition.\n"
    "2. Return false ONLY if the query is entirely content-free, purely generic, or expresses a broad issue without any identifiable symptom, component, or failure mode.\n"
    "3. If uncertain, default to true.\n\n"
    "Respond with valid JSON only.\n"
    'Schema: {"is_specific_enough": true|false, "reasoning": "<one concise sentence>"}'
)


def precheck_node(state: AgentState) -> dict:
    prompt = PRECHECK_USER_TEMPLATE.replace("{query}", state.query)
    from services.llm import generate_structured
    try:
        data = generate_structured(prompt, system=PRECHECK_SYSTEM_PROMPT)
        if not data.get("is_specific_enough", True):
            return {
                "abstained": True,
                "precheck_rejected": True,
                "answer": "This query is too vague to search the incident database. Please provide more details like service names, error codes, or specific symptoms.",
            }
    except Exception as e:
        logger.warning(f"precheck_node failed: {e}")
    return {}


def route_after_precheck(state: AgentState) -> str:
    if state.abstained:
        return "end"
    return "rewrite"


def route_after_confidence(state: AgentState) -> str:
    if state.confidence in ("HIGH", "MEDIUM"):
        return "generate"
    if state.retry_count < get_max_retries():
        return "rewrite"
    return "abstain"



def build_graph() -> StateGraph:
    workflow = StateGraph(AgentState)
    
    workflow.add_node("precheck", precheck_node)
    workflow.add_node("rewrite", rewrite_query_node)
    workflow.add_node("retrieve", retrieve_node)
    workflow.add_node("confidence", confidence_check_node)
    workflow.add_node("generate", generate_node)
    workflow.add_node("abstain", abstain_node)
    
    workflow.set_entry_point("precheck")
    
    workflow.add_conditional_edges(
        "precheck",
        route_after_precheck,
        {
            "end": END,
            "rewrite": "rewrite"
        }
    )
    
    workflow.add_edge("rewrite", "retrieve")
    workflow.add_edge("retrieve", "confidence")
    
    workflow.add_conditional_edges(
        "confidence",
        route_after_confidence,
        {
            "generate": "generate",
            "rewrite": "rewrite",
            "abstain": "abstain"
        }
    )
    
    workflow.add_edge("generate", END)
    workflow.add_edge("abstain", END)
    
    return workflow.compile()


agent_graph = build_graph()


def run_agent(query: str) -> AgentState:
    """
    Entry point to invoke the Phase 3 Agent on a single query.
    Returns the final AgentState.
    """
    initial_state = AgentState(query=query)
    result_dict = agent_graph.invoke(initial_state.model_dump())
    return AgentState(**result_dict)


def build_scoring_graph() -> StateGraph:
    """
    A lighter graph used only for bulk eval scoring.
    Stops after confidence/abstain check instead of calling generate_node,
    saving thousands of tokens since scoring metrics don't need the answer string.
    """
    workflow = StateGraph(AgentState)
    
    workflow.add_node("precheck", precheck_node)
    workflow.add_node("rewrite", rewrite_query_node)
    workflow.add_node("retrieve", retrieve_node)
    workflow.add_node("confidence", confidence_check_node)
    workflow.add_node("abstain", abstain_node)
    
    workflow.set_entry_point("precheck")
    
    workflow.add_conditional_edges(
        "precheck",
        route_after_precheck,
        {
            "end": END,
            "rewrite": "rewrite"
        }
    )
    
    workflow.add_edge("rewrite", "retrieve")
    workflow.add_edge("retrieve", "confidence")
    
    workflow.add_conditional_edges(
        "confidence",
        route_after_confidence,
        {
            "generate": END,
            "rewrite": "rewrite",
            "abstain": "abstain"
        }
    )
    
    workflow.add_edge("abstain", END)
    
    return workflow.compile()


scoring_graph = build_scoring_graph()

def run_scoring_agent(query: str) -> AgentState:
    initial_state = AgentState(query=query)
    result_dict = scoring_graph.invoke(initial_state.model_dump())
    return AgentState(**result_dict)
