from contextlib import asynccontextmanager

from fastapi import FastAPI

from db.database import Base, engine, SessionLocal
from routers import incidents, query
from services.bm25_index import BM25Index


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Build the BM25 index once at startup and store it in app.state.
    Both routers access it via request.app.state.bm25_index.

    The index is rebuilt (not just reused) on every POST /incidents so it
    stays consistent with the live vector index. See services/bm25_index.py.
    """
    db = SessionLocal()
    try:
        app.state.bm25_index = BM25Index(db)
    finally:
        db.close()
    yield
    # Shutdown: nothing to release (BM25Index holds no external resources)


# Create all tables defined in models/db_models.py if they don't exist.
# In production you'd use Alembic migrations; create_all() is appropriate
# for solo/portfolio development.
Base.metadata.create_all(bind=engine)

app = FastAPI(
    title="Incident Investigator",
    description=(
        "Semantic search + reasoning over an org's incident history. "
        "Ingests postmortems and synthetic logs, answers incident descriptions "
        "with grounded root-cause analysis and citations.\n\n"
        "Phase 2: hybrid BM25 + vector retrieval with cross-encoder reranking."
    ),
    version="0.2.0",
    lifespan=lifespan,
)

app.include_router(incidents.router)
app.include_router(query.router)


@app.get("/health")
def health():
    """Liveness check — confirm the app is running and DB tables exist."""
    return {"status": "ok"}
