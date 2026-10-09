"""
services/embedder.py — Text chunking and local embedding.

Phase 1: Priority-based splitting (paragraph → line → sentence),
         NOT a raw fixed-size cut. Almost always breaks at a natural boundary.
         Target: ~500 tokens per chunk, ~50-token overlap.

Phase 2 upgrade: chunk_text_by_headers() — splits on ## section headers first,
         so Timeline, Root Cause, Resolution, etc. each become their own chunk
         with a populated section_type. Falls back to RecursiveCharacterTextSplitter
         within any oversized section (mainly long Timelines).

Phase 3 addition: make_chunk_summary_cheap() — generates a short (~1-sentence)
         summary per chunk. Used by rerank_by_summary() (services/reranker.py)
         instead of full chunk_text to cut cross-encoder input length ~3-5x.
         Populated at ingestion and backfilled for existing rows by
         scripts/backfill_chunk_summaries.py.

Embedding model: all-MiniLM-L6-v2
  - Dimension: 384 (must match EMBEDDING_DIM in models/db_models.py)
  - Runs entirely locally — no API call, no cost, no network dependency
  - ~80MB model, loads once at startup (~2-3s), then fast per-call
  - Chosen over bge-large because: no GPU required, fast on CPU,
    sufficient quality for this corpus size (~100-200 chunks total).
    bge-large (1024-dim) is documented as a Phase 2 upgrade path if
    retrieval quality proves to be the bottleneck in eval.
"""
import re
import logging

from langchain_text_splitters import RecursiveCharacterTextSplitter
from sentence_transformers import SentenceTransformer

logger = logging.getLogger(__name__)

# ~500 tokens × 4 chars/token ≈ 2000 chars. Using chars as proxy since
# RecursiveCharacterTextSplitter measures in characters, not tokens.
# Overlap: ~50 tokens × 4 ≈ 200 chars — prevents content split across
# a chunk boundary from being orphaned.
CHUNK_SIZE_CHARS = 2000
CHUNK_OVERLAP_CHARS = 200

# Load once at module import time. First load downloads ~80MB; subsequent
# runs use the local HuggingFace cache (~/.cache/huggingface/).
_embedding_model = SentenceTransformer("all-MiniLM-L6-v2")

_splitter = RecursiveCharacterTextSplitter(
    chunk_size=CHUNK_SIZE_CHARS,
    chunk_overlap=CHUNK_OVERLAP_CHARS,
    # Priority order: paragraph break → line break → sentence → word → char.
    # Only hard-cuts mid-sentence as a last resort.
    separators=["\n\n", "\n", ". ", " ", ""],
)

# =============================================================================
# Phase 2: Structure-aware chunking
#
# Header set derived from actual files in data/postmortems/, not just from
# postmortem_template.md. The template lists a subset; real postmortems use
# a superset. Both must be recognised or the chunker silently falls back to
# naive splitting for any unrecognised header.
# =============================================================================

# Canonical ## header strings (lowercased for case-insensitive matching).
# Any ## header NOT in this set triggers a logging.warning() at ingestion time.
CANONICAL_HEADERS = {
    "date", "authors", "status", "summary", "impact",
    "root cause", "trigger", "resolution", "detection",
    "timeline", "action items", "lessons learned", "related services/errors",
}

# Maps matched header text → section_type value written to the DB Chunk row.
# Headers that are pure metadata (date, authors, status) map to "metadata"
# since they don't carry diagnostic content for retrieval.
HEADER_TO_SECTION_TYPE: dict[str, str] = {
    "timeline":                 "timeline",
    "root cause":               "root_cause",
    "resolution":               "resolution",
    "related services/errors":  "related_errors",
    "summary":                  "summary",
    "impact":                   "impact",
    "detection":                "detection",
    "action items":             "action_items",
    "lessons learned":          "lessons_learned",
    "trigger":                  "trigger",
    "date":                     "metadata",
    "authors":                  "metadata",
    "status":                   "metadata",
}

# Matches "## Header Text" lines — case-insensitive, whitespace-tolerant.
# Captures everything after "## " as the header label.
_HEADER_RE = re.compile(r"^##\s+(.+)$", re.MULTILINE | re.IGNORECASE)

# Reuse Phase 1 token budget as the per-section size ceiling.
# Sections that exceed this fall back to _splitter; all sub-chunks
# inherit the parent section's section_type.
MAX_SECTION_CHARS = CHUNK_SIZE_CHARS  # ~2000 chars ≈ 500 tokens


def chunk_text_by_headers(text: str) -> list[dict]:
    """
    Split postmortem markdown by ## section headers (Phase 2 chunking).

    Returns a list of dicts:
        {"text": str, "section_type": str | None}

    Contract:
    - Each ## section becomes one dict unless it exceeds MAX_SECTION_CHARS,
      in which case it's split by _splitter (RecursiveCharacterTextSplitter)
      and all sub-chunks inherit the parent section's section_type.
    - Short sections (e.g. a one-line Impact) are NOT merged — a small,
      precise chunk is still useful and merging destroys header boundaries.
    - If a header is not in CANONICAL_HEADERS, a WARNING is logged and the
      section is still chunked (no exception raised — graceful degradation).
    - If ZERO ## headers match the document, a WARNING is logged and the
      entire text is returned as one chunk with section_type=None (same
      result as Phase 1 naive chunking, but with a visible log signal).

    The `# Incident: ...` title line (H1) is intentionally excluded — it is
    not a content section and should not become a standalone chunk.
    """
    header_matches = list(_HEADER_RE.finditer(text))

    # No ## headers found — degrade gracefully to naive split
    if not header_matches:
        logger.warning(
            "chunk_text_by_headers: zero ## headers matched in document "
            "(first 80 chars: %r). Falling back to naive split.",
            text[:80],
        )
        return [{"text": text, "section_type": None}]

    chunks: list[dict] = []

    for i, match in enumerate(header_matches):
        header_label = match.group(1).strip().lower()

        # Determine section body: text from end of this header line to start of next
        section_start = match.end()
        section_end = header_matches[i + 1].start() if i + 1 < len(header_matches) else len(text)
        section_body = text[section_start:section_end].strip()

        # Optionally include the header line itself in the chunk text so the
        # section_type label is not the only context clue for the reranker.
        full_section_text = f"{match.group(0)}\n{section_body}".strip()

        if not full_section_text:
            continue

        # Validate header — warn on non-canonical but don't skip
        if header_label not in CANONICAL_HEADERS:
            logger.warning(
                "chunk_text_by_headers: unrecognised header '## %s'. "
                "section_type will be None. Add to CANONICAL_HEADERS if intentional.",
                match.group(1).strip(),
            )

        section_type = HEADER_TO_SECTION_TYPE.get(header_label, None)

        # Skip chunks that are purely metadata (Date, Authors, Status)
        # They add noise to the retrieval pool without providing diagnostic value
        if section_type == "metadata":
            continue

        # Oversized section: fall back to _splitter within section, inherit section_type
        if len(full_section_text) > MAX_SECTION_CHARS:
            sub_texts = _splitter.split_text(full_section_text)
            for sub_text in sub_texts:
                chunks.append({"text": sub_text, "section_type": section_type})
        else:
            chunks.append({"text": full_section_text, "section_type": section_type})

    return chunks


# =============================================================================
# Phase 3: Chunk summary generation
# =============================================================================

# Matches a leading ## or ### header line (the first line of stored chunk_text,
# because chunk_text_by_headers() always prepends the header to the section body).
_LEADING_HEADER_RE = re.compile(r"^#+\s*.+?\n", re.DOTALL)


def make_chunk_summary_cheap(section_type: str | None, chunk_text: str) -> str:
    """
    Generate a short (~1-sentence) summary of a chunk for reranking.

    Why this exists:
        The cross-encoder reranker scores (query, text) pairs. Real chunk_text
        averages 336 chars (~500-token sections). chunk_summary targets ~100-150
        chars — a 3-5x reduction in cross-encoder input length, which is the
        basis for the Phase 3 latency projection (~600-900ms vs ~2100ms baseline).
        See Decision 2 in phase3_build_decisions.md.

    What it does:
        1. Strips the leading "## Header" line that chunk_text_by_headers() always
           prepends. Without this, the "first sentence" is the header text itself,
           which is noise for the reranker.
        2. Collapses internal whitespace/newlines to a single space.
        3. Extracts the first sentence (split on ". ").
        4. Prefixes with a human-readable section label (e.g. "Root Cause:").

    Args:
        section_type: The Chunk.section_type value (e.g. 'root_cause'), or None
                      for chunks where section detection failed.
        chunk_text:   The full stored chunk text (Chunk.chunk_text).

    Returns:
        A single-sentence string, always non-empty. Maximum useful length ~150 chars.
        Falls back to the first 150 chars of the body if no sentence boundary exists.

    Unit-test contract (verify against the full ~360-chunk corpus before Step 2):
        - Output must NOT start with '#' (header stripped correctly).
        - Output must NOT be empty or 'No content.'  for any real postmortem chunk.
        - Output must start with '<Label>: ' where Label is the section type.
    """
    # Step 1: strip leading ## or ### header line
    body = _LEADING_HEADER_RE.sub("", chunk_text.strip(), count=1).strip()

    # Step 2: collapse all internal whitespace and newlines to single spaces
    body = " ".join(body.split())

    # Step 3: extract first sentence
    if not body:
        first_sentence = "No content."
    else:
        sentences = body.split(". ")
        first_sentence = sentences[0].strip()
        if not first_sentence:
            # Degenerate: split produced empty first element
            first_sentence = body[:150].strip() or "No content."

    # Ensure it ends with a period
    if first_sentence and not first_sentence.endswith("."):
        first_sentence += "."

    # Step 4: prefix with section label
    label = section_type.replace("_", " ").title() if section_type else "Section"
    return f"{label}: {first_sentence}"




# =============================================================================
# Phase 1 chunking — unchanged, used as fallback and by test_phase1.py
# =============================================================================

def chunk_text(text: str) -> list[str]:
    """
    Split raw postmortem markdown into overlapping chunks.
    Returns at least one chunk (the full text if it fits in one chunk).

    Phase 1 baseline — used as the within-section fallback in chunk_text_by_headers()
    and kept unchanged so test_phase1.py continues to pass.
    """
    return _splitter.split_text(text)


def embed_texts(texts: list[str]) -> list[list[float]]:
    """
    Embed a batch of text strings locally.
    Returns a list of 384-dimensional float vectors.
    No API call — runs entirely on CPU.
    """
    vectors = _embedding_model.encode(texts, convert_to_numpy=True)
    return vectors.tolist()
