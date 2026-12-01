def choose_strategy(diagnosis: dict, attempt: int, previous: str | None = None, validation_feedback: str = "") -> tuple[str, str]:
    category = diagnosis.get("category", "unknown")
    complexity = len(diagnosis.get("evidence", []))
    if attempt > 1 and validation_feedback:
        strategy = "feedback-driven"
        reason = "The previous candidate did not pass validation; incorporate the concrete validation feedback."
    elif category in ("unknown", "ambiguous") or diagnosis.get("confidence", 0) < .45 or complexity >= 5:
        strategy, reason = "context-aware", "The diagnosis is uncertain or the failure has several clues; preserve the available log and workflow context."
    elif category == "dependency":
        strategy, reason = "few-shot", "Dependency failures recur and benefit from analogous, conservative resolution patterns."
    elif category in ("test failure", "build error"):
        strategy, reason = "role-based", "A specialized DevOps perspective helps separate code/test intent from pipeline mechanics."
    else:
        strategy, reason = "zero-shot", "The failure is specific and clearly evidenced, so a direct request is sufficient."
    if previous and strategy == previous and attempt > 1:
        strategy = "context-aware"
        reason += " The prior strategy is retained only if needed; adding full context makes this prompt materially different."
    return strategy, reason
