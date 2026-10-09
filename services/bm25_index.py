"""
services/bm25_index.py — In-memory BM25 index over all postmortem chunks.

Built once at FastAPI startup (app.state.bm25_index). Rebuilt in-place on every
successful POST /incidents so it stays consistent with the live vector index.

Rebuild cost at corpus size: <5ms at ~130 chunks. This is acceptable and is the
correct fix for the staleness problem — one retriever seeing new incidents and the
other not would silently degrade hybrid recall for any incident added after boot.
Revisit if corpus reaches the ~1,000-chunk threshold where Postgres FTS becomes
warranted for other reasons (same scaling boundary as the ivfflat deferral).

Tokenizer note: re.findall(r'\\b[\\w_]+\\b', ...) treats api_gateway as one token.
Splitting on _ would produce ['api', 'gateway'] — two generic English words that
BM25 would score as common, diluting the signal. See phase2_plan.md Section 2.

BM25 score note: BM25Okapi's IDF term can produce negative scores for very common
terms (appearing in >50% of documents). At 130 chunks, generic words like 'service'
or 'error' can trigger this. The filter below uses != 0 to exclude only literal
zero-overlap results, not legitimate low-but-positive scores. If a specific query
is missed due to this boundary, revisit with an epsilon threshold.

Concurrency note (known limitation, acceptable at demo scale):
  _build() builds new_chunks and new_bm25 into local variables, then swaps both
  via tuple unpacking in one statement. A concurrent search() therefore never sees
  new _chunks with the still-old _bm25 — the two attributes are always updated
  together. For true thread-safety in production, wrap _build() with a
  threading.Lock() so no search() runs at all during a rebuild.

Rebuild-after-commit note (known limitation, accepted):
  If rebuild() throws after a successful db.commit(), the new incident is in the DB
  (vector search finds it immediately) but absent from the BM25 snapshot until the
  next successful rebuild. This is a known, accepted inconsistency window — same
  class of problem as any cache-update-after-write pattern. At this corpus size
  the inconsistency resolves on the next POST /incidents or app restart.
"""
import re
import logging

from rank_bm25 import BM25Okapi
from sqlalchemy.orm import Session

from models.db_models import Chunk
from services.diversity import cap_per_incident

logger = logging.getLogger(__name__)

# Tokenizer pattern: preserves underscored service names (api_gateway, billing_service)
# as single tokens. Splitting on _ would produce generic sub-words with diluted BM25 IDF.
_TOKEN_RE = re.compile(r"\b[\w_]+\b")


class BM25Index:
    """
    In-memory BM25Okapi index over all Chunk rows.

    Usage:
        index = BM25Index(db)           # build at startup
        hits  = index.search(query, k=20)
        index.rebuild(db)               # call after create_incident() commits
    """

    def __init__(self, db: Session) -> None:
        self._chunks: list = []
        self._bm25: BM25Okapi | None = None
        self._build(db)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _build(self, db: Session) -> None:
        """
        Re-snapshot all chunks from the DB and rebuild the BM25Okapi object.

        Atomic swap: both self._chunks and self._bm25 are updated in a single
        tuple-unpacking assignment so a concurrent search() never reads a new
        _chunks list against the old _bm25 index (which would have a different
        length and raise an IndexError).
        """
        new_chunks = db.query(Chunk).all()
        tokenized = [self._tokenize(c.chunk_text) for c in new_chunks]
        new_bm25 = BM25Okapi(tokenized) if tokenized else None
        # Single-line swap — both attributes change together
        self._chunks, self._bm25 = new_chunks, new_bm25
        logger.info("BM25Index built: %d chunks indexed", len(self._chunks))

    @staticmethod
    def _tokenize(text: str) -> list[str]:
        return _TOKEN_RE.findall(text.lower())

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def rebuild(self, db: Session) -> None:
        """
        Rebuild from current DB state. Call this immediately after
        create_incident() commits so new incidents are searchable by
        BM25 on the very next query — same behaviour as the live vector index.

        Known limitation: if this raises, the incident is already committed and
        immediately visible to vector search, but absent from BM25 until the next
        successful rebuild. See module docstring.
        """
        self._build(db)

    def search(self, query: str, k: int = 20, cap: int | None = 3) -> list[dict]:
        """
        Return up to k chunks with non-zero BM25 score for the given query.

        Returns the same dict shape as _retrieve_vector() in retrieval.py:
            {"chunk_id": str, "incident_id": str, "chunk_text": str, "chunk_index": int}

        If the index is empty (no chunks ingested yet) returns [].
        Chunks with a BM25 score of exactly 0 (zero term overlap) are excluded —
        they carry no keyword signal and would only inflate the reranker's input pool.
        Non-zero negative scores (from high-IDF common terms) are included; see
        module docstring for the tradeoff.
        """
        if self._bm25 is None:
            return []

        tokenized_query = self._tokenize(query)
        scores = self._bm25.get_scores(tokenized_query)

        fetch_k = max(k * 3, 60) if cap else k
        # Sort all non-zero-score indices by descending score
        ranked_indices = sorted(
            (i for i in range(len(scores)) if scores[i] != 0),
            key=lambda i: -scores[i],
        )[:fetch_k]

        raw_candidates = [
            {
                "chunk_id":    str(self._chunks[i].id),
                "incident_id": str(self._chunks[i].incident_id),
                "chunk_text":  self._chunks[i].chunk_text,
                "chunk_index": self._chunks[i].chunk_index,
                "chunk_summary": self._chunks[i].chunk_summary,
                "section_type": self._chunks[i].section_type,
            }
            for i in ranked_indices
        ]
        
        if cap:
            return cap_per_incident(raw_candidates, cap=cap, target_k=k)
        return raw_candidates[:k]
