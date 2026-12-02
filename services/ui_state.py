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

    # 1. Precheck rejection: structured flags first, legacy fallbacks preserved for saved eval rows
    if abstained and (
        bool(state.get("precheck_rejected", False))
        or state.get("abstain_source") == "precheck"
        or nodes_executed == ["precheck"]
        or answer.startswith("This query is too vague")
        or (
            not state.get("insufficient_evidence", False)
            and not state.get("abstain_node_called", False)
            and state.get("raw_answer") is None
            and not candidates
            and not candidates_count
            and not state.get("confidence")
        )
    ):
        return "precheck_rejected"

    # 2. Low confidence candidate list (Option B from abstain_node: abstained is False, low_confidence is True)
    low_confidence = bool(
        state.get("low_confidence", False)
        or answer.startswith("Retrieved candidate incidents (low confidence):")
    )
    if low_confidence:
        return "low_confidence_list"

    # 3. Answer generated stating insufficient evidence (structured flag, or legacy un-abstained row anywhere in text)
    if bool(state.get("insufficient_evidence", False)) or (
        not abstained and "insufficient evidence" in answer.lower()
    ):
        return "answer_insufficient"

    # 4. Refusal (abstained is True after retrieval, via gate or citation validator)
    if abstained:
        return "refusal"

    # 5. Cited answer generated (abstained is False)
    return "answer"
