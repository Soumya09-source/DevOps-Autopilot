"""Repository-aware bounded remediation cycle; original repository remains read-only."""
from datetime import datetime, timezone
import json, uuid
from pathlib import Path
from agents.investigation_agent import investigate
from agents.fix_generation_agent import generate_fix
from config import settings
from prompt_engine.adaptive_selector import choose_strategy
from prompt_engine.prompt_templates import build_prompt
from prompt_engine.refinement import refinement_context
from tools.git_manager import repository_state
from tools.patch_applier import apply_changes
from tools.repository_inspector import inspect_repository
from tools.security_utils import redact_secrets, safe_relative_path
from tools.validation_tools import validate_workspace
from tools.workspace_manager import isolated_copy

def run_repository_agent(repository: str, log: str, workflow_path: str | None = None, max_attempts: int = 3,
                         on_event=None, approval_decider=None, investigation_id: str | None = None) -> dict:
    def emit(text):
        if on_event: on_event(text)
    if not 1 <= max_attempts <= 3: raise ValueError("max_attempts must be between one and three.")
    root = Path(repository).resolve(strict=True)
    if not root.is_dir(): raise ValueError("Repository path must be a directory.")
    safe_log = redact_secrets(log)
    emit("Repository inspection started")
    original_state = repository_state(root)
    repo_context = inspect_repository(root, safe_log, workflow_path)
    workflow_text = ""
    if workflow_path:
        rel = safe_relative_path(workflow_path)
        target = (root / rel).resolve()
        if root != target and root not in target.parents: raise ValueError("Workflow path must be inside the repository.")
        if not target.is_file(): raise ValueError("Workflow YAML path does not exist inside the repository.")
        workflow_text = redact_secrets(target.read_text(encoding="utf-8"))
    else:
        workflow_files = [p for p in repo_context.get("files", []) if p.lower().startswith(".github/workflows/") and p.lower().endswith((".yml", ".yaml"))]
        if len(workflow_files) == 1:
            workflow_path = workflow_files[0]
            workflow_text = redact_secrets((root / safe_relative_path(workflow_path)).read_text(encoding="utf-8"))
        elif len(workflow_files) > 1:
            repo_context["multiple_workflows"] = workflow_files
    emit(f"Repository inspection completed: {len(repo_context.get('files', []))} relevant files found")
    repo_context["workflow_path"] = workflow_path
    run_id = investigation_id or (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8])
    report_dir = Path(__file__).resolve().parents[1] / "storage" / "remediations" / run_id
    report_dir.mkdir(parents=True, exist_ok=True)
    limit = min(max_attempts, settings.max_attempts)
    if approval_decider is not None and not settings.use_langgraph:
        raise RuntimeError("The API approval workflow requires USE_LANGGRAPH=true.")
    state = {"repository": str(root), "log": safe_log, "workflow": workflow_text, "workflow_path": workflow_path,
             "repo_context": repo_context, "original_state": original_state, "attempt": 1, "previous_strategy": None,
             "feedback": "", "history": [], "report_dir": str(report_dir), "max_attempts": limit, "session_id": run_id}
    graph = None
    if settings.use_langgraph:
        from workflow.graph import build_repository_graph
        if approval_decider is not None:
            try:
                from langgraph.checkpoint.sqlite import SqliteSaver
                from config import settings as app_settings
                checkpoint_path = Path(app_settings.history_path).resolve().parent / "checkpoints.sqlite"
                checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
                with SqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
                    graph = build_repository_graph(limit, approval_pause=True, checkpointer=saver)
                    result = _invoke_graph(graph, state, run_id, on_event, approval_decider)
            except ImportError as exc:
                raise RuntimeError("API approvals require langgraph-checkpoint-sqlite; install requirements.txt.") from exc
        else:
            graph = build_repository_graph(limit)
            if graph is not None:
                result = _invoke_graph(graph, state, run_id, on_event)
    if graph is not None or approval_decider is not None:
        if approval_decider is not None and graph is None:
            raise RuntimeError("The API approval workflow could not initialize LangGraph.")
        if approval_decider is not None:
            pass  # The SQLite-backed graph was invoked within its connection context above.
        for item in result.get("history", []):
            if item.get("strategy") != "not-run":
                emit(f"Attempt {item['attempt']}/{limit}: {item['strategy']} prompting; validation {item['validation']['status']}")
    else:
        if approval_decider is not None:
            raise RuntimeError("API approval pause/resume requires LangGraph with checkpoint support enabled.")
        state.update(_investigate_state(state, {"configurable": {"on_event": on_event}}))
        for _ in range(limit):
            update = _attempt_state(state, {"configurable": {"on_event": on_event}})
            state.update(update)
            item = state["history"][-1]
            if item.get("strategy") != "not-run":
                emit(f"Attempt {item['attempt']}/{limit}: {item['strategy']} prompting; validation {item['validation']['status']}")
            if (
                item["validation"]["passed"]
                or item.get("blocked")
                or not item.get("retryable", False)
            ):
                break
        result = state
    return _outcome_from_state(result)

def _invoke_graph(graph, state, thread_id, on_event, approval_decider=None):
    from langgraph.types import Command
    config = {"configurable": {"thread_id": thread_id, "on_event": on_event}}
    result = graph.invoke(state, config=config)
    if approval_decider is not None and result.get("__interrupt__"):
        payload = result["__interrupt__"][0].value
        decision = approval_decider(payload)
        result = graph.invoke(Command(resume=decision), config=config)
    return result

def resume_repository_approval(thread_id: str, decision: str, on_event=None) -> dict:
    """Resume a durable LangGraph approval interrupt after an API process restart."""
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.types import Command
    checkpoint_path = Path(settings.history_path).resolve().parent / "checkpoints.sqlite"
    with SqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
        graph = __import__("workflow.graph", fromlist=["build_repository_graph"]).build_repository_graph(3, approval_pause=True, checkpointer=saver)
        config = {"configurable": {"thread_id": thread_id, "on_event": on_event}}
        result = graph.invoke(Command(resume=decision), config=config)
    return _outcome_from_state(result)

def _outcome_from_state(result):
    history = result.get("history", [])
    if not history: raise RuntimeError("Agent workflow returned without an attempt report.")
    final = history[-1]
    candidate_validated = (
        final.get("validation", {}).get("passed")
        and final.get("changes")
        and final.get("patch_application", {}).get("applied")
    )
    status = result.get("remediation_status") or ("validated" if candidate_validated else "unresolved")
    outcome = {"status": status, "run_id": result.get("session_id", ""), "report_dir": result.get("report_dir", ""),
               "repository": result["repository"], "original_state": result["original_state"], "diagnosis": result["diagnosis"],
               "repo_context": result.get("repo_context", {}), "attempts": history, "fix": final["fix"], "changes": final["changes"], "diff": final["diff"],
               "validation": final["validation"], "approval_status": result.get("approval_status", "pending" if candidate_validated else "not-eligible"),
               "application_result": result.get("application_result")}
    _record_history(outcome)
    report_dir = Path(outcome["report_dir"])
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "final-report.json").write_text(json.dumps({k: v for k, v in outcome.items() if k != "original_state"}, indent=2), encoding="utf-8")
    return outcome

def _affected_step(workflow_text, log):
    if not workflow_text: return None
    try:
        from tools.yaml_parser import parse_yaml
        data = parse_yaml(workflow_text) or {}
        needle = next((line.strip() for line in log.splitlines() if any(w in line.lower() for w in ("error", "failed", "failure"))), "").lower()
        for job_name, job in (data.get("jobs", {}) or {}).items():
            for step in (job or {}).get("steps", []) or []:
                if not isinstance(step, dict): continue
                label = str(step.get("name") or step.get("run") or step.get("uses") or "")
                if label and any(token in needle for token in label.lower().split() if len(token) > 4): return {"job": job_name, "step": label}
        return None
    except Exception: return None

def _emit(config, message):
    callback = (config or {}).get("configurable", {}).get("on_event") if isinstance(config, dict) else None
    if callback: callback(message)

def _investigate_state(state, config=None):
    emit_context = state["repo_context"]
    _emit(config, "Failure analysis started")
    diagnosis = investigate(state["log"], state.get("workflow", ""), emit_context)
    diagnosis["workflow_step"] = None if diagnosis.get("no_failure_detected") else _affected_step(state.get("workflow", ""), state["log"])
    if emit_context.get("multiple_workflows") and not state.get("workflow_path"):
        diagnosis.setdefault("missing_information", []).append("Specify which workflow YAML file failed: " + ", ".join(emit_context["multiple_workflows"]))
    _emit(config, f"Failure analysis completed: {diagnosis['category']} — {diagnosis['root_cause']}")
    return {"diagnosis": diagnosis}

def _attempt_state(state, config=None):
    attempt = state.get("attempt", 1)
    category = state.get("diagnosis", {}).get("category")
    diagnosis = state.get("diagnosis", {})
    if category in {"unknown", "ambiguous"} or diagnosis.get("empty_project") or diagnosis.get("failure_detail_missing") or diagnosis.get("no_failure_detected"):
        if diagnosis.get("empty_project"):
            reason = "The repository's inspected src/ implementation and tests/ modules are empty. There is no implemented behavior to test or a safe code change to propose. Add the application implementation and meaningful tests, then rerun CI."
            summary = "No patch proposed — repository source and test modules are empty"
        elif diagnosis.get("failure_detail_missing"):
            reason = "The supplied log confirms that the pytest command failed but does not contain the failed test name, assertion output, or traceback. A repository-specific patch would be a guess. Upload the complete failed test output before retrying."
            summary = "No patch proposed — pytest failure details are missing"
        elif diagnosis.get("no_failure_detected"):
            reason = "The supplied log shows the pytest suite passed. There is no pytest failure to fix in this run; select the failed Actions run and investigate its failing job."
            summary = "No fix proposed — the supplied test run passed"
        else:
            reason = "The log does not isolate one failing workflow step and root cause. More focused evidence is required before proposing a code change."
            summary = "No fix proposed — more failure context needed"
        _emit(config, f"Remediation skipped: {reason}")
        fix = {"summary": summary, "explanation": reason,
               "risks": "A speculative change could affect unrelated failures.", "changes": [], "model": "evidence-gate"}
        validation = {"passed": False, "status": "not_run",
                      "checks": [{"name": "failure diagnosis", "status": "not_run", "passed": False, "details": reason}],
                      "details": "Validation was not run because no specific failure or safe patch was identified."}
        patch_result = {"applied": False, "error": reason, "files": [], "diff": ""}
        entry = {"attempt": attempt, "strategy": "not-run", "previous_strategy": state.get("previous_strategy"),
                 "reason": reason, "previous_feedback": state.get("feedback", ""),
                 "prompt": "", "diagnosis": state["diagnosis"], "fix": fix, "changes": [],
                 "patch_application": {key: value for key, value in patch_result.items() if key != "diff"},
                 "diff": "", "validation": validation, "blocked": True}
        report_dir = Path(state["report_dir"])
        (report_dir / f"attempt-{attempt}.diff").write_text("", encoding="utf-8")
        (report_dir / f"attempt-{attempt}.json").write_text(json.dumps({key: value for key, value in entry.items() if key != "prompt"}, indent=2), encoding="utf-8")
        history = list(state.get("history", [])) + [entry]
        return {"history": history, "latest": entry, "validation": validation, "fix": fix,
                "changes": [], "diff": "", "remediation_status": "unresolved", "approval_status": "not-eligible"}
    if attempt > 1:
        _emit(config, f"Feedback refinement attempt {attempt} started")
        previous_attempts = state.get("history", [])
        previous_attempt = previous_attempts[-1] if previous_attempts else {}
        feedback = refinement_context(
            previous_attempt.get("prompt", ""),
            diagnosis,
            previous_attempt.get("fix", {}),
            previous_attempt.get("validation", {}),
            previous_attempts,
            state.get("repo_context"),
        )
    else:
        feedback = state.get("feedback", "")
    previous = state.get("previous_strategy")
    strategy, reason = choose_strategy(diagnosis, attempt, previous, feedback)
    if attempt > 1: _emit(config, f"Feedback refinement completed for attempt {attempt}")
    _emit(config, f"Prompt strategy selected: {strategy} — {reason}")
    prompt = build_prompt(strategy, diagnosis, state["log"], state.get("workflow", ""), feedback, state.get("repo_context"))
    fix = generate_fix(state["diagnosis"], prompt, state.get("repo_context"))
    changes = fix.get("changes", [])
    repeated_patch = any(
        not (item.get("validation") or {}).get("passed") and _same_patch(changes, item.get("changes", []))
        for item in state.get("history", [])
    ) if changes else False
    if repeated_patch:
        changes = []
        fix["summary"] = "Repeated failed patch rejected"
        fix["explanation"] = "The generated patch matches a previous candidate that did not pass validation."
        fix["note"] = "A repeated failed patch is not applied or validated again."
        fix["changes"] = []
    if changes:
        _emit(config, f"Fix generation completed: {fix.get('summary', 'candidate prepared')}")
    else:
        _emit(config, f"Fix generation produced no patch: {fix.get('summary', 'No file changes were returned.')}")
    blocked = not changes
    existing = {str(path).lower() for path in state.get("repo_context", {}).get("files", [])}
    for change in changes:
        if not isinstance(change, dict):
            changes = []; fix["summary"] = "Rejected malformed patch"; fix["changes"] = changes
            break
        try: relative = safe_relative_path(str(change.get("path", "")))
        except ValueError:
            changes = []; fix["summary"] = "Rejected unsafe patch path"; fix["changes"] = changes
            break
        allowed_new_manifest = (state["diagnosis"].get("category") == "dependency" and str(relative.parent) == "."
                                and relative.name.lower() in {"requirements.txt", "pyproject.toml", "setup.cfg", "package.json"})
        if relative.as_posix().lower() not in existing and not allowed_new_manifest:
            changes = []; fix["summary"] = "Rejected patch targeting an uninspected repository file"; fix["changes"] = changes
            break
        if any(isinstance(value, str) and redact_secrets(value) != value for value in change.values()):
            changes = []; fix["summary"] = "Rejected candidate containing secret-like content"; fix["changes"] = changes
            break
    fix = _sanitize_output(fix)
    blocked = not changes
    if blocked:
        reason = f"{fix.get('summary', 'No actionable patch generated.')}. {fix.get('note', 'The fix generator returned no file changes.')}"
        patch_result = {"applied": False, "error": reason, "files": [], "diff": ""}
        validation = {"passed": False, "status": "unavailable", "checks": [{"name": "patch generation", "status": "unavailable", "passed": False, "details": reason}],
                      "details": "Validation was skipped because the agent generated no file changes. " + reason}
    else:
        with isolated_copy(state["repository"]) as workspace:
            patch_result = apply_changes(workspace["path"], changes)
            if patch_result["applied"]: _emit(config, "Patch applied to isolated repository copy")
            else: _emit(config, f"Patch application failed: {patch_result.get('error', 'No actionable changes were provided.')}")
            if patch_result["applied"]:
                validation = validate_workspace(workspace["path"], state["diagnosis"], state["log"], patch_result["files"])
            else:
                validation = {"passed": False, "status": "failed", "checks": [{"name": "patch application", "status": "failed", "passed": False, "details": patch_result["error"]}],
                              "details": "Candidate patch could not be applied safely to the isolated copy."}
    if validation["status"] == "not_run":
        _emit(config, f"Validation not_run: {validation['details']}")
    else:
        _emit(config, f"Validation completed: {validation['status']}")
    retryable = (
        not validation.get("passed")
        and not blocked
        and validation.get("status") == "failed"
    )
    entry = {"attempt": attempt, "strategy": strategy, "previous_strategy": previous,
             "reason": reason, "previous_feedback": feedback, "prompt": prompt, "diagnosis": state["diagnosis"], "fix": fix,
             "changes": changes, "retryable": retryable,
             "patch_application": {k: v for k, v in patch_result.items() if k != "diff"},
             "diff": patch_result.get("diff", ""), "validation": validation, "blocked": blocked}
    report_dir = Path(state["report_dir"])
    (report_dir / f"attempt-{attempt}.diff").write_text(entry["diff"], encoding="utf-8")
    (report_dir / f"attempt-{attempt}.json").write_text(json.dumps({k: v for k, v in entry.items() if k != "prompt"}, indent=2), encoding="utf-8")
    history = list(state.get("history", [])) + [entry]
    updates = {"history": history, "latest": entry, "validation": validation, "fix": fix, "changes": changes, "diff": entry["diff"]}
    if retryable:
        updates.update({"previous_strategy": strategy, "attempt": attempt + 1,
                        "feedback": redact_secrets(f"Latest validation feedback: {validation['details']}\nPatch application: {patch_result.get('error') or 'Patch applied.'}")})
    return updates

def _same_patch(candidate, previous):
    def signature(changes):
        if not isinstance(changes, list) or not changes:
            return None
        normalized = []
        for change in changes:
            if not isinstance(change, dict):
                return None
            path, original, replacement = (change.get("path"), change.get("original"), change.get("replacement"))
            if not all(isinstance(value, str) for value in (path, original, replacement)):
                return None
            normalized.append((path.replace("\\", "/").casefold(), original, replacement))
        return tuple(sorted(normalized))
    current = signature(candidate)
    return current is not None and current == signature(previous)

def _record_history(outcome):
    path = Path(settings.history_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try: old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    except (json.JSONDecodeError, OSError): old = []
    executed = [attempt for attempt in outcome["attempts"] if attempt.get("strategy") != "not-run"]
    old.append({"status": outcome["status"], "category": outcome["diagnosis"]["category"],
                "attempt_count": len(executed), "strategies": [a["strategy"] for a in executed],
                "model": outcome["fix"].get("model", "unknown"), "run_id": outcome["run_id"]})
    path.write_text(json.dumps(old, indent=2), encoding="utf-8")

def _sanitize_output(value):
    if isinstance(value, str): return redact_secrets(value)
    if isinstance(value, list): return [_sanitize_output(item) for item in value]
    if isinstance(value, dict): return {key: _sanitize_output(item) for key, item in value.items()}
    return value
