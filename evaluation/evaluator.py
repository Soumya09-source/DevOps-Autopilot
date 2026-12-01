"""Reproducible scenario evaluation. Every row is computed and saved at runtime."""
import json, os
from datetime import datetime, timezone
from pathlib import Path
from agents.investigation_agent import investigate
from agents.fix_generation_agent import generate_fix
from prompt_engine.prompt_templates import build_prompt
from tools.validation_tools import validate
from evaluation.metrics import summarize

APPROACHES = ("zero-shot", "few-shot", "context-aware", "adaptive")

def run_evaluation(dataset_path: str | Path, output_path: str | Path | None = None) -> dict:
    dataset_path = Path(dataset_path)
    data = json.loads(dataset_path.read_text(encoding="utf-8"))
    output_path = Path(output_path or dataset_path.parent / "results.json")
    all_results = {"run_at_utc": datetime.now(timezone.utc).isoformat(), "model": os.getenv("GEMINI_MODEL", "offline-rules"),
                   "api_enabled": bool(os.getenv("GEMINI_API_KEY")), "dataset": dataset_path.name, "results": {}}
    for approach in APPROACHES:
        rows = []
        for case in data:
            diagnosis = investigate(case["log"], case.get("workflow", ""))
            strategy = ("context-aware" if approach == "adaptive" and diagnosis["confidence"] < .45 else
                        "few-shot" if approach == "adaptive" and diagnosis["category"] == "dependency" else
                        "role-based" if approach == "adaptive" else approach)
            prompt = build_prompt(strategy, diagnosis, case["log"], case.get("workflow", ""))
            fix = generate_fix(diagnosis, prompt)
            validation = validate(diagnosis, case.get("workflow", ""))
            relevant = bool(diagnosis["evidence"] and fix.get("explanation") and case["category"].split()[0].lower() in (diagnosis["category"] + " " + prompt).lower())
            rows.append({"scenario": case["id"], "root_cause_correct": diagnosis["root_cause"] == case["root_cause"],
                         "validation_passed": validation["passed"], "attempts": 1, "relevance": int(relevant),
                         "strategy": strategy, "diagnosis": diagnosis["root_cause"], "fix_summary": fix.get("summary"),
                         "validation": validation})
        all_results["results"][approach] = {"metrics": summarize(rows), "scenarios": rows}
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(all_results, indent=2), encoding="utf-8")
    return all_results
