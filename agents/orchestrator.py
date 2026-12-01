"""Bounded investigate -> prompt -> propose -> validate loop."""
import json
from pathlib import Path
from agents.investigation_agent import investigate
from agents.fix_generation_agent import generate_fix
from prompt_engine.adaptive_selector import choose_strategy
from prompt_engine.prompt_templates import build_prompt
from tools.validation_tools import validate
from tools.log_parser import redact
from config import settings

def run_agent(log: str, workflow: str = "", max_attempts: int | None = None, history_path: str | None = None, on_event=None) -> dict:
    def emit(msg):
        if on_event: on_event(msg)
    limit = max_attempts or settings.max_attempts
    if settings.use_langgraph:
        from workflow.graph import build_graph
        graph = build_graph(limit)
        if graph is not None:
            emit("Running LangGraph investigation and bounded refinement workflow")
            state = graph.invoke({"log": log, "workflow": workflow, "attempt": 1, "history": [], "feedback": ""})
            history = state.get("history", [])
            for item in history:
                emit(f"Attempt {item['attempt']}: {item['strategy']} — {item['reason']}")
                emit(f"Validation {'passed' if item['validation']['passed'] else 'failed'}")
            outcome = {"status": "validated" if state["validation"]["passed"] else "exhausted",
                       "diagnosis": state["diagnosis"], "attempts": history,
                       "fix": state["fix"], "validation": state["validation"]}
            _save_history(outcome, history_path)
            return outcome
    diagnosis = investigate(log, workflow)
    emit("Investigation completed")
    history = []
    previous = None
    feedback = ""
    for attempt in range(1, limit + 1):
        strategy, reason = choose_strategy(diagnosis, attempt, previous, feedback)
        prompt = build_prompt(strategy, diagnosis, log, workflow, feedback)
        emit(f"Attempt {attempt}: {strategy} — {reason}")
        fix = generate_fix(diagnosis, prompt)
        result = validate(diagnosis, workflow)
        entry = {"attempt": attempt, "strategy": strategy, "previous_strategy": previous,
                 "reason": reason, "prompt": prompt, "diagnosis": diagnosis, "fix": fix, "validation": result}
        history.append(entry)
        emit(f"Validation {'passed' if result['passed'] else 'failed'}")
        if result["passed"]:
            break
        feedback = result["details"]
        previous = strategy
    outcome = {"status": "validated" if history[-1]["validation"]["passed"] else "exhausted",
               "diagnosis": diagnosis, "attempts": history, "fix": history[-1]["fix"], "validation": history[-1]["validation"]}
    _save_history(outcome, history_path)
    return outcome

def _save_history(outcome: dict, history_path: str | None = None):
    path = Path(history_path or settings.history_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try: old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    except (json.JSONDecodeError, OSError): old = []
    attempts = outcome.get("attempts", [])
    old.append({"status": outcome["status"],
                "category": outcome.get("diagnosis", {}).get("category", "unknown"),
                "strategies": [item.get("strategy", "unknown") for item in attempts],
                "attempt_count": len(attempts),
                "model": attempts[-1].get("fix", {}).get("model", "unknown") if attempts else "unknown"})
    path.write_text(json.dumps(old, indent=2), encoding="utf-8")
