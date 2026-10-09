"""
scripts/backfill_chunk_summaries.py — Phase 3 Step 1 migration.

Two operations in sequence:
  1. ALTER TABLE chunks ADD COLUMN chunk_summary TEXT  (idempotent — skips if column
     already exists, so this script is safe to run more than once).
  2. Backfill chunk_summary for every Chunk row where it is currently NULL, using
     make_chunk_summary_cheap(section_type, chunk_text).

Why not a re-seed:
  chunk_summary is independent of the embedding column. Re-seeding would regenerate
  ~360 embeddings for zero benefit. See Decision 1 in phase3_build_decisions.md.

Run from the project root:
    python scripts/backfill_chunk_summaries.py

Verification:
  After backfill, the script prints a summary report. Read it before proceeding to
  Step 2 (rerank_by_summary). The unit-test contract from make_chunk_summary_cheap()
  must pass on all rows:
    - No summary starts with '#'   -> header not stripped correctly
    - No summary is empty          -> degenerate section
    - Every summary starts with '<Label>: '
"""
import os
import sys
import statistics

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text
from db.database import SessionLocal, engine
from models.db_models import Chunk
from services.embedder import make_chunk_summary_cheap

# How many rows to UPDATE per transaction. Keep small enough to avoid long-lock
# contention on a live DB; large enough to finish fast.
BATCH_SIZE = 50


def add_column_if_missing() -> None:
    """
    ALTER TABLE chunks ADD COLUMN chunk_summary TEXT -- idempotent.
    PostgreSQL raises an error if the column already exists; we catch that
    specifically and treat it as a no-op (not a re-run failure).
    """
    with engine.begin() as conn:
        try:
            conn.execute(text("ALTER TABLE chunks ADD COLUMN chunk_summary TEXT"))
            print("[migration] ALTER TABLE chunks ADD COLUMN chunk_summary TEXT -- done.")
        except Exception as exc:
            if "already exists" in str(exc).lower():
                print("[migration] chunk_summary column already exists -- skipping ALTER.")
            else:
                raise


def backfill(batch_size: int = BATCH_SIZE) -> list[str]:
    """
    Read all Chunk rows with chunk_summary IS NULL, generate summaries,
    write back in batches. Returns the list of generated summaries for the
    verification report.
    """
    db = SessionLocal()
    try:
        null_chunks = (
            db.query(Chunk)
            .filter(Chunk.chunk_summary.is_(None))
            .order_by(Chunk.chunk_index)
            .all()
        )

        if not null_chunks:
            print("[backfill] No NULL chunk_summary rows found -- nothing to do.")
            return []

        print(f"[backfill] Found {len(null_chunks)} rows with NULL chunk_summary.")

        summaries: list[str] = []
        for i in range(0, len(null_chunks), batch_size):
            batch = null_chunks[i : i + batch_size]
            for chunk in batch:
                summary = make_chunk_summary_cheap(chunk.section_type, chunk.chunk_text)
                chunk.chunk_summary = summary
                summaries.append(summary)
            db.commit()
            print(
                f"[backfill]   committed batch {i // batch_size + 1} "
                f"({min(i + batch_size, len(null_chunks))}/{len(null_chunks)} rows)"
            )

        return summaries
    finally:
        db.close()


def verify(summaries: list[str]) -> None:
    """
    Print a verification report. Flags any summaries that violate the
    unit-test contract defined in make_chunk_summary_cheap()'s docstring.
    """
    print("\n" + "=" * 60)
    print("VERIFICATION REPORT")
    print("=" * 60)

    if not summaries:
        print("No summaries generated (all rows already had chunk_summary).")
        return

    lengths = [len(s) for s in summaries]
    print(f"  Total summaries generated : {len(summaries)}")
    print(f"  Length  min / mean / max  : "
          f"{min(lengths)} / {statistics.mean(lengths):.1f} / {max(lengths)}")

    # Contract checks
    header_violations = [s for s in summaries if s.startswith("#")]
    empty_violations  = [s for s in summaries if not s.strip() or s.strip() == "Section: No content."]
    label_violations  = [s for s in summaries if ": " not in s]

    print(f"\n  Contract violations:")
    print(f"    Starts with '#' (header not stripped)  : {len(header_violations)}")
    print(f"    Empty or 'No content.'                 : {len(empty_violations)}")
    print(f"    Missing '<Label>: ' prefix             : {len(label_violations)}")

    if header_violations:
        print("\n  !! Header violations (first 3):")
        for s in header_violations[:3]:
            print(f"     {s[:120]!r}")

    if empty_violations:
        print("\n  !! Empty/no-content violations (first 3):")
        for s in empty_violations[:3]:
            print(f"     {s!r}")

    if not (header_violations or empty_violations or label_violations):
        print("\n  All contract checks passed -- safe to proceed to Step 2.")
    else:
        print(
            "\n  Contract violations found. Fix make_chunk_summary_cheap() and"
            " re-run before proceeding to Step 2 (rerank_by_summary)."
        )

    print("\n  Sample summaries (first 5):")
    for s in summaries[:5]:
        print(f"    {s[:120]!r}")
    print("=" * 60)


if __name__ == "__main__":
    print("Phase 3 Step 1 -- chunk_summary migration\n")
    add_column_if_missing()
    summaries = backfill()
    verify(summaries)
