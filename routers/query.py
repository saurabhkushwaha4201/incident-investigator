"""
routers/query.py — POST /query endpoint.

Phase 1: naive top-k retrieval → LLM generation with retrieved context.
         No reranking, no hybrid search — this is the baseline.

Phase 2: hybrid BM25 + vector retrieval → cross-encoder reranking → LLM generation.
         BM25 index is built at startup and stored in app.state.bm25_index.
         Retrieval pipeline: retrieve_hybrid() → rerank() → build_query_prompt() → generate()

cited_incidents uses dict.fromkeys() (not set()) to preserve the reranker's ordering.
set() conversion would discard the order the cross-encoder just produced.
dict.fromkeys() deduplicates while keeping the first occurrence of each incident_id,
which is the highest-ranked chunk from that incident.
"""
from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from db.database import get_db
from models.schemas import QueryRequest, QueryResponse
from services.retrieval import retrieve_hybrid
from services.reranker import rerank
from services.diversity import cap_per_incident
from services.llm import generate, build_query_prompt, INVESTIGATOR_SYSTEM_PROMPT, Role

router = APIRouter()


@router.post("/query", response_model=QueryResponse)
def query_incidents(
    request: Request,
    payload: QueryRequest,
    db: Session = Depends(get_db),
):
    """
    Given an incident description:
      1. Run hybrid BM25 + vector retrieval → up to 40 candidate chunks
      2. Cross-encoder reranking → top-k most relevant chunks
      3. Build a context-stuffed prompt
      4. Call the LLM (Groq runtime model) for a grounded, cited answer
    Returns the answer and the incident UUIDs cited, in reranker-ranked order.
    """
    bm25_index = request.app.state.bm25_index

    # Phase 2 pipeline: hybrid retrieval → rerank → generate
    candidates = retrieve_hybrid(db, payload.query, bm25_index, k=20)
    
    # Rerank all 40 candidates, then cap to 2 chunks per incident, target 5 total
    reranked_all = rerank(payload.query, candidates, top_k=40)
    capped_reranked = cap_per_incident(reranked_all, cap=2, target_k=payload.k)

    prompt = build_query_prompt(payload.query, capped_reranked)
    answer = generate(prompt, role=Role.RUNTIME, system=INVESTIGATOR_SYSTEM_PROMPT)

    # Preserve reranker order: highest-ranked incident first.
    # dict.fromkeys() deduplicates while keeping first-seen (= highest-score) order.
    cited = list(dict.fromkeys(c["incident_id"] for c in capped_reranked))

    return QueryResponse(answer=answer, cited_incidents=cited)
