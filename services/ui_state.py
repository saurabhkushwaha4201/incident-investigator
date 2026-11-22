"""
services/ui_state.py — Pure state classifier for Phase 3.5 UI terminal states.
"""
from typing import Any, Dict


def classify_terminal(state: Dict[str, Any]) -> str:
    """
    Classify the terminal state of an agent run into one of five states:
    - 'precheck_rejected': Query rejected by precheck before retrieval (vague/non-incident).
    - 'low_confidence_list': Confidence check rated LOW, routed to Option B candidate postmortems list.
    - 'refusal': Abstained after retrieval (via confidence gate or citation validator refusal).
    - 'answer_insufficient': Answer generated stating 'Insufficient evidence' while citing related candidate incidents.
    - 'answer': Cited answer citing retrieved postmortems (not stating insufficient evidence).
    """
    answer = (state.get("answer") or "").strip()
    abstained = bool(state.get("abstained", False))
    candidates = state.get("candidates") or []
    candidates_count = state.get("candidates_count", len(candidates))
    nodes_executed = state.get("nodes_executed") or []

    # 1. Precheck rejection: query rejected by precheck before retrieval
    if abstained and (
        nodes_executed == ["precheck"]
        or answer.startswith("This query is too vague")
        or (not candidates and not candidates_count and not state.get("confidence"))
    ):
        return "precheck_rejected"

    # 2. Low confidence candidate list (Option B from abstain_node: abstained is False, low_confidence is True)
    low_confidence = bool(
        state.get("low_confidence", False)
        or answer.startswith("Retrieved candidate incidents (low confidence):")
    )
    if low_confidence:
        return "low_confidence_list"

    # 3. Refusal (abstained is True after retrieval, via gate or citation validator)
    if abstained:
        return "refusal"

    # 4 & 5. Answer generated (abstained is False)
    if answer.lower().startswith("insufficient evidence"):
        return "answer_insufficient"

    return "answer"
