from services.utils import norm_id

def cap_per_incident(results: list[dict], cap: int, target_k: int) -> list[dict]:
    """
    Takes an ordered list of candidate chunks and enforces a maximum
    number of chunks per unique incident_id, preserving the original order.
    Truncates the final list to target_k.
    """
    capped_results = []
    incident_counts = {}

    for r in results:
        inc_id = norm_id(r["incident_id"])
        count = incident_counts.get(inc_id, 0)
        
        if count < cap:
            capped_results.append(r)
            incident_counts[inc_id] = count + 1
            
        if len(capped_results) == target_k:
            break
            
    return capped_results
