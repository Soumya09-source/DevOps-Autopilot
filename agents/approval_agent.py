"""Explicit approval gate: only validated outcomes can reach Git application."""
from tools.git_manager import apply_approved

def apply_after_approval(outcome: dict) -> dict:
    if outcome.get("status") != "validated" or not outcome.get("validation", {}).get("passed"):
        return {"applied": False, "error": "This remediation did not pass failure-specific validation."}
    if not outcome.get("changes") or not outcome.get("diff"):
        return {"applied": False, "error": "There is no actionable patch to apply."}
    return apply_approved(outcome["repository"], outcome["original_state"], outcome["changes"], outcome["diff"])
