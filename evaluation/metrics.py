def summarize(rows: list[dict]) -> dict:
    n = len(rows) or 1
    return {"root_cause_identification_accuracy": sum(r["root_cause_correct"] for r in rows)/n,
            "fix_validation_success_rate": sum(r["validation_passed"] for r in rows)/n,
            "average_attempts": sum(r["attempts"] for r in rows)/n,
            "response_relevance": sum(r["relevance"] for r in rows)/n}
