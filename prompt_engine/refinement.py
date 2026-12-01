import json


def _validation_evidence(validation: dict) -> dict:
    checks = []
    for check in validation.get("checks", []):
        if not isinstance(check, dict) or check.get("passed") is True:
            continue
        checks.append(
            {
                "name": str(check.get("name", "validation check"))[:200],
                "status": str(check.get("status", "unknown"))[:40],
                "details": str(check.get("details", ""))[:2000],
            }
        )
    return {
        "status": str(validation.get("status", "unknown"))[:40],
        "details": str(validation.get("details", ""))[:4000],
        "checks": checks[:12],
    }


def refinement_context(previous_prompt: str, diagnosis: dict, fix: dict, validation: dict,
                       previous_attempts: list[dict] | None = None,
                       repository_context: dict | None = None) -> str:
    """Build bounded, evidence-bearing feedback for the next prompt attempt."""
    parts = [f"Previous prompt:\n{previous_prompt}\nDiagnosis:\n{diagnosis}\nCandidate fix:\n{fix}\n"
             f"Validation feedback:\n{json.dumps(_validation_evidence(validation), ensure_ascii=False)}"]
    attempts = []
    for attempt in (previous_attempts or [])[-2:]:
        attempts.append({
            "attempt": attempt.get("attempt"),
            "strategy": attempt.get("strategy"),
            "prompt": str(attempt.get("prompt", ""))[:4000],
            "changes": attempt.get("changes", []),
            "validation": _validation_evidence(attempt.get("validation") or {}),
        })
    if attempts:
        parts.append("Previous failed attempts (do not repeat their patches):\n" +
                     json.dumps(attempts, ensure_ascii=False, default=str)[:12000])
    context = repository_context or {}
    repository_text = str(context.get("context", ""))
    if repository_text:
        parts.append("Relevant repository context:\n" + repository_text[:12000])
    elif context.get("files"):
        parts.append("Relevant repository files:\n" +
                     json.dumps(context["files"][:100], ensure_ascii=False, default=str))
    return "\n\n".join(parts)
