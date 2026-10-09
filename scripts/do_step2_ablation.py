import sys
import os
import json
import time
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from db.database import SessionLocal
from models.db_models import Chunk, Incident
from services.bm25_index import BM25Index
from services.reranker import rerank
from services.embedder import embed_texts
from services.utils import norm_id

# Config A: Old diversity (no norm_id)
def old_cap_per_incident(results: list[dict], cap: int, target_k: int) -> list[dict]:
    capped = []
    counts = {}
    for r in results:
        inc_id = r["incident_id"]
        count = counts.get(inc_id, 0)
        if count < cap:
            capped.append(r)
            counts[inc_id] = count + 1
        if len(capped) == target_k:
            break
    return capped

# Config B/C: Fixed diversity (with norm_id)
def fixed_cap_per_incident(results: list[dict], cap: int, target_k: int) -> list[dict]:
    capped = []
    counts = {}
    for r in results:
        inc_id = norm_id(r["incident_id"])
        count = counts.get(inc_id, 0)
        if count < cap:
            capped.append(r)
            counts[inc_id] = count + 1
        if len(capped) == target_k:
            break
    return capped

# Hybrid retrieval builder
def build_retrieval(db, query, bm25, pre_cap, old_diversity=False):
    cap_fn = old_cap_per_incident if old_diversity else fixed_cap_per_incident
    
    # BM25
    bm25_cands = bm25.search(query, k=20)
    
    # Vector
    query_vector = embed_texts([query])[0]
    fetch_k = max(20 * 3, 60) if pre_cap else 20
    v_results = (
        db.query(Chunk)
        .order_by(Chunk.embedding.cosine_distance(query_vector))
        .limit(fetch_k)
        .all()
    )
    vector_cands = [
        {
            "chunk_id": str(c.id),
            "incident_id": str(c.incident_id),
            "chunk_text":  c.chunk_text,
            "chunk_index": c.chunk_index,
            "chunk_summary": c.chunk_summary,
            "section_type": c.section_type,
        }
        for c in v_results
    ]
    
    if pre_cap:
        vector_cands = cap_fn(vector_cands, cap=pre_cap, target_k=20)
    else:
        vector_cands = vector_cands[:20]
        
    # Hybrid merge (ignoring duplicates for now as done in original phase 2)
    seen_chunks = set()
    merged = []
    for c in bm25_cands + vector_cands:
        cid = str(c["chunk_id"])
        if cid not in seen_chunks:
            merged.append(c)
            seen_chunks.add(cid)
            
    # Rerank
    reranked = rerank(query, merged, top_k=40)
    
    # Post cap
    return cap_fn(reranked, cap=2, target_k=5)

def run():
    db = SessionLocal()
    bm25 = BM25Index(db)
    
    with open("data/eval_set.json", "r", encoding="utf-8") as f:
        eval_set = {d["id"]: d for d in json.load(f)}
        
    incidents = db.query(Incident.id, Incident.title).all()
    title_to_id = {i.title: norm_id(i.id) for i in incidents}
    
    from services.agent import retrieve_node, AgentState
    print("=== RETRIEVAL ABLATION (ATTEMPT 0) ===")
    
    metrics = {
        "A": {"top1": 0, "top5": 0, "time": 0.0},
        "B": {"top1": 0, "top5": 0, "time": 0.0},
        "C": {"top1": 0, "top5": 0, "time": 0.0},
        "Graph": {"top1": 0, "top5": 0, "time": 0.0}
    }
    
    ranks = {}
    
    configs = [
        ("A", True, True),   # old_diversity=True, pre_cap=3
        ("B", False, True),  # old_diversity=False, pre_cap=3
        ("C", False, False)  # old_diversity=False, pre_cap=None
    ]
    
    for eid, d in eval_set.items():
        query = d["query"]
        expected = d.get("expected_source_doc")
        if not expected: continue
        expected_id = title_to_id.get(expected)
        if not expected_id: continue
        
        ranks[eid] = {}
        for name, old_div, pre_cap in configs:
            # timing
            times = []
            for _ in range(3):
                t0 = time.time()
                cands = build_retrieval(db, query, bm25, pre_cap=3 if pre_cap else None, old_diversity=old_div)
                times.append(time.time() - t0)
            metrics[name]["time"] += sum(times)/3.0
            
            # evaluate
            inc_ids = list(dict.fromkeys(norm_id(c["incident_id"]) for c in cands))
            rank = inc_ids.index(expected_id) + 1 if expected_id in inc_ids else -1
            ranks[eid][name] = rank
            ranks[eid][f"{name}_chunks"] = [c["chunk_id"] for c in cands]
            
            if rank == 1: metrics[name]["top1"] += 1
            if 1 <= rank <= 5: metrics[name]["top5"] += 1
            
    # Print table
    print(f"{'Eval ID':10} | {'Config A':8} | {'Config B':8} | {'Config C':8}")
    print("-" * 45)
    for eid in sorted(ranks.keys()):
        ra = ranks[eid]["A"]
        rb = ranks[eid]["B"]
        rc = ranks[eid]["C"]
        print(f"{eid:10} | {ra:8} | {rb:8} | {rc:8}")
        
    print("\n--- METRICS ---")
    for name in ["A", "B", "C"]:
        t1 = metrics[name]["top1"]
        t5 = metrics[name]["top5"]
        t = metrics[name]["time"] / 30.0 * 1000.0
        print(f"Config {name}: Top-1 {t1}/30 | Top-5 {t5}/30 | Latency {t:.1f} ms/query")
        
    # Graph
    print("\n--- DIFF AGAINST HISTORY (Graph vs Config A/B/C) ---")
    for eid in sorted(ranks.keys()):
        query = eval_set[eid]["query"]
        expected = eval_set[eid].get("expected_source_doc")
        expected_id = title_to_id.get(expected)
        
        initial_state = AgentState(query=query)
        graph_cands = retrieve_node(initial_state)["candidates"]
        graph_chunk_ids = [c["chunk_id"] for c in graph_cands]
        
        a_match = "MATCH" if graph_chunk_ids == ranks[eid]["A_chunks"] else "MISMATCH"
        b_match = "MATCH" if graph_chunk_ids == ranks[eid]["B_chunks"] else "MISMATCH"
        c_match = "MATCH" if graph_chunk_ids == ranks[eid]["C_chunks"] else "MISMATCH"
        print(f"{eid}: vs A={a_match}, vs B={b_match}, vs C={c_match}")
        
    print("\n--- A vs B ANALYSIS ---")
    for eid in sorted(ranks.keys()):
        if ranks[eid]["A"] != ranks[eid]["B"]:
            # Re-run and trace why
            print(f"{eid}: A={ranks[eid]['A']} vs B={ranks[eid]['B']}")
            
            # Trace B drops
            expected = eval_set[eid].get("expected_source_doc")
            expected_id = title_to_id.get(expected)
            
            q = eval_set[eid]["query"]
            # A
            v_a = build_retrieval_trace(db, q, bm25, pre_cap=3, old_diversity=True, expected_id=expected_id)
            # B
            v_b = build_retrieval_trace(db, q, bm25, pre_cap=3, old_diversity=False, expected_id=expected_id)
            
            print(f"  A pre-rerank matches: {v_a['pre']}")
            print(f"  B pre-rerank matches: {v_b['pre']}")
            print(f"  A post-rerank matches: {v_a['post']}")
            print(f"  B post-rerank matches: {v_b['post']}")

def build_retrieval_trace(db, query, bm25, pre_cap, old_diversity, expected_id):
    cap_fn = old_cap_per_incident if old_diversity else fixed_cap_per_incident
    bm25_cands = bm25.search(query, k=20)
    query_vector = embed_texts([query])[0]
    fetch_k = max(20 * 3, 60) if pre_cap else 20
    v_results = db.query(Chunk).order_by(Chunk.embedding.cosine_distance(query_vector)).limit(fetch_k).all()
    vector_cands = [{"chunk_id": str(c.id), "incident_id": str(c.incident_id), "chunk_text": c.chunk_text, "chunk_index": c.chunk_index} for c in v_results]
    
    if pre_cap:
        vector_cands = cap_fn(vector_cands, cap=pre_cap, target_k=20)
    else:
        vector_cands = vector_cands[:20]
        
    seen_chunks = set()
    merged = []
    for c in bm25_cands + vector_cands:
        cid = str(c["chunk_id"])
        if cid not in seen_chunks:
            merged.append(c)
            seen_chunks.add(cid)
            
    pre = sum(1 for c in merged if norm_id(c["incident_id"]) == expected_id)
            
    reranked = rerank(query, merged, top_k=40)
    post_cap = cap_fn(reranked, cap=2, target_k=5)
    post = sum(1 for c in post_cap if norm_id(c["incident_id"]) == expected_id)
    
    return {"pre": pre, "post": post}

if __name__ == "__main__":
    run()
