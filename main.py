from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from db.database import Base, engine, SessionLocal
from routers import incidents, query, investigate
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
        "Ingests postmortems and synthetic logs, answers incident descriptions, "
        "root-cause analysis with citations.\n\n"
        "Phase 2: hybrid BM25 + vector retrieval with cross-encoder reranking.\n"
        "Phase 3: LangGraph agentic triage with confidence gating and citation validation.\n"
        "Phase 3.5: SSE streaming investigation API."
    ),
    version="0.3.0",
    lifespan=lifespan,
)

# CORS configuration restricted to Vite dev origin
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(incidents.router)
app.include_router(query.router)
app.include_router(investigate.router)


@app.get("/health")
def health():
    """Liveness check — confirm the app is running and DB tables exist."""
    return {"status": "ok"}
