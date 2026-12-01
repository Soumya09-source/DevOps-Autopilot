"""Safe YAML parsing and basic GitHub Actions workflow inspection."""
from pathlib import Path
import yaml

def parse_yaml(text: str):
    return yaml.safe_load(text)

def inspect_workflow(text: str) -> dict:
    try:
        data = parse_yaml(text)
        if not isinstance(data, dict):
            return {"valid": False, "error": "Workflow YAML root must be a mapping.", "steps": []}
        steps = []
        jobs = data.get("jobs", {}) or {}
        if isinstance(jobs, dict):
            for job_name, job in jobs.items():
                for step in (job or {}).get("steps", []) or []:
                    if isinstance(step, dict):
                        steps.append({"job": job_name, "name": step.get("name", ""), "uses": step.get("uses", ""), "run": step.get("run", "")})
        return {"valid": True, "error": None, "steps": steps, "jobs": list(jobs) if isinstance(jobs, dict) else []}
    except yaml.YAMLError as exc:
        return {"valid": False, "error": str(exc), "steps": []}
