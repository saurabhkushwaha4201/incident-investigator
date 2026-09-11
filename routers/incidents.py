"""
routers/incidents.py — POST /incidents endpoint.

This is the single ingestion path for all incident data:
  - Used by the seed script (scripts/seed_incidents.py) for the initial load
  - Used for any future live additions via the Phase 3.5 UI
  - No separate batch-load path exists

On each call the endpoint atomically:
  1. Chunks + embeds the postmortem body → inserts into `chunks` (pgvector)
     Phase 2: structure-aware chunking with section_type populated
  2. Generates matching synthetic log rows → inserts into `logs`
  3. Rebuilds the BM25 index (app.state.bm25_index) so the new incident is
     immediately searchable by BM25 — same behaviour as the live vector index
  4. Returns incident_id on success
"""
from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from db.database import get_db
from models.schemas import IncidentCreateRequest, IncidentCreateResponse
from services.ingestion import create_incident

router = APIRouter()


@router.post("/incidents", response_model=IncidentCreateResponse)
def add_incident(
    request: Request,
    payload: IncidentCreateRequest,
    db: Session = Depends(get_db),
):
    """
    Ingest one incident: chunk + embed the postmortem (section-aware, Phase 2),
    generate synthetic logs, rebuild BM25 index.
    All DB writes are atomic — partial writes are never committed.
    BM25 rebuild happens after commit — see services/bm25_index.py for the
    known post-commit inconsistency window if rebuild() throws.
    """
    incident = create_incident(
        db=db,
        title=payload.title,
        postmortem_body=payload.postmortem_body,
        service_tags=payload.service_tags,
        timeline=[e.model_dump() for e in payload.timeline],
        bm25_index=request.app.state.bm25_index,  # rebuild after commit
    )
    return IncidentCreateResponse(status="indexed", incident_id=str(incident.id))
