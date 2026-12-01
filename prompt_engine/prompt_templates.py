from tools.log_parser import redact

def build_prompt(strategy: str, diagnosis: dict, log: str, workflow: str = "", feedback: str = "", repository_context: dict | None = None) -> str:
    log, workflow, feedback = redact(log), redact(workflow), redact(feedback)
    repository_text = redact((repository_context or {}).get("context", ""))[:24000]
    base = f"Failure category: {diagnosis.get('category', 'unknown')}\nRoot cause hypothesis: {diagnosis.get('root_cause', 'Not yet established')}\nEvidence: {diagnosis.get('evidence', [])}"
    if strategy == "zero-shot":
        return "Give one minimal, evidence-grounded correction. State assumptions and risks. Do not invent files or evidence.\n" + base
    if strategy == "few-shot":
        return ("Examples: missing Python package -> add the evidenced package to the project's declared dependency file; wrong package version -> align the declared version with supported runtime constraints. "
                "Use an example only if it matches the evidence. Return a minimal correction.\n" + base)
    if strategy == "role-based":
        return "You are a senior DevOps engineer reviewing a failed CI run. Separate confirmed facts from hypotheses and propose the smallest safe correction.\n" + base
    if strategy == "feedback-driven":
        return f"Revise the prior proposal to address this validation feedback: {feedback}. Do not repeat a candidate that failed the same check.\n" + base + f"\nRepository files:\n{repository_text}\nWorkflow context:\n{workflow[:8000]}\nRelevant log:\n{log[-8000:]}"
    return ("Use all supplied context. Cite the exact evidence supporting each change; when evidence is insufficient, ask for information instead of guessing.\n" + base +
            f"\nRepository files:\n{repository_text}\nWorkflow YAML:\n{workflow[:8000]}\nLog context:\n{log[-8000:]}")
