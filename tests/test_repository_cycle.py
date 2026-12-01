import shutil
from pathlib import Path
from dataclasses import replace
from agents import repository_agent

def _candidate(diagnosis, prompt, repository_context):
    return {"summary":"Repair the failing test", "explanation":"Small test fixture correction", "files":["tests/test_case.py"],
            "changes":[{"path":"tests/test_case.py", "original":"broken", "replacement":"fixed", "explanation":"replace fixture", "reason":"addresses observed assertion"}],
            "risks":[], "assumptions":[], "model":"mock"}

def test_retries_are_bounded_and_original_stays_unchanged(tmp_path, monkeypatch):
    repo = tmp_path / "repo"; (repo / "tests").mkdir(parents=True)
    target = repo / "tests" / "test_case.py"; target.write_text("broken")
    prompts = []; validations = []; refinements = []
    monkeypatch.setattr(repository_agent, "settings", replace(repository_agent.settings, use_langgraph=False, history_path=str(tmp_path / "history.json")))
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    monkeypatch.setattr(repository_agent, "inspect_repository", lambda *args: {
        "files":["tests/test_case.py"], "context":"REPO_CONTEXT_MARKER", "project_types":["python"],
        "file_sizes":{"tests/test_case.py":6},
    })
    original_refinement_context = repository_agent.refinement_context
    def capture_refinement_context(*args):
        refinements.append(args)
        return original_refinement_context(*args)
    monkeypatch.setattr(repository_agent, "refinement_context", capture_refinement_context)
    def generate(diagnosis, prompt, context):
        prompts.append(prompt)
        candidate = _candidate(diagnosis, prompt, context)
        candidate["changes"][0]["replacement"] = f"fixed-{len(prompts)}"
        return candidate
    monkeypatch.setattr(repository_agent, "generate_fix", generate)
    def validate(workspace, diagnosis, log, files):
        validations.append(files)
        passed = len(validations) == 3
        return {
            "passed": passed,
            "status": "passed" if passed else "failed",
            "checks": [
                {
                    "name": "tests",
                    "status": "passed" if passed else "failed",
                    "passed": passed,
                    "details": "tests passed"
                    if passed
                    else "AssertionError: expected 1, got 0",
                }
            ],
            "details": "Validation checks completed.",
        }
    monkeypatch.setattr(repository_agent, "validate_workspace", validate)
    outcome = repository_agent.run_repository_agent(str(repo), "FAILED tests/test_case.py AssertionError: expected 1, got 0")
    try:
        assert outcome["status"] == "validated", outcome["validation"]
        assert len(outcome["attempts"]) == 3
        assert [item["strategy"] for item in outcome["attempts"]] == ["role-based", "feedback-driven", "context-aware"]
        assert len(set(prompts)) == 3
        assert len(refinements) == 2
        assert "AssertionError: expected 1, got 0" in refinements[0][3]["checks"][0]["details"]
        assert refinements[0][4][0]["changes"][0]["replacement"] == "fixed-1"
        assert "REPO_CONTEXT_MARKER" in refinements[0][5]["context"]
        assert "fixed-1" in prompts[1]
        assert "AssertionError: expected 1, got 0" in prompts[1]
        assert target.read_text() == "broken"
        assert all(files == ["tests/test_case.py"] for files in validations)
    finally:
        shutil.rmtree(outcome["report_dir"], ignore_errors=True)


def test_unavailable_first_validation_stops_without_a_duplicate_retry(
    tmp_path, monkeypatch
):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    target = repo / "calculator.py"
    original = "def add(a, b):\n    return a - b\n\ndef multiply(a, b):\n    return a + b\n"
    target.write_text(original)
    generated = []
    monkeypatch.setattr(
        repository_agent,
        "settings",
        replace(
            repository_agent.settings,
            use_langgraph=False,
            history_path=str(tmp_path / "history.json"),
        ),
    )
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    monkeypatch.setattr(
        repository_agent,
        "inspect_repository",
        lambda *args: {
            "files": ["calculator.py", "tests/test_calculator.py"],
            "context": original + "def test_add(): ...\ndef test_multiply(): ...",
            "project_types": ["python"],
            "file_sizes": {
                "calculator.py": len(original),
                "tests/test_calculator.py": 48,
            },
        },
    )

    def generate(*args):
        generated.append(args)
        return {
            "summary": "Correct add and multiply",
            "explanation": "Use the expected operators.",
            "changes": [
                {
                    "path": "calculator.py",
                    "original": "    return a - b",
                    "replacement": "    return a + b",
                },
                {
                    "path": "calculator.py",
                    "original": "    return a + b",
                    "replacement": "    return a * b",
                },
            ],
            "model": "mock",
        }

    monkeypatch.setattr(repository_agent, "generate_fix", generate)

    def unavailable_validation(workspace, diagnosis, log, files):
        assert files == ["calculator.py"]
        patched = (Path(workspace) / "calculator.py").read_text()
        assert "return a + b" in patched
        assert "return a * b" in patched
        return {
            "passed": False,
            "status": "unavailable",
            "details": "Fix is not verified because container validation was unavailable.",
            "checks": [
                {
                    "name": "Docker image",
                    "status": "unavailable",
                    "passed": False,
                    "details": "The validation image could not be pulled.",
                }
            ],
        }

    monkeypatch.setattr(
        repository_agent, "validate_workspace", unavailable_validation
    )

    outcome = repository_agent.run_repository_agent(
        str(repo),
        "FAILED tests/test_calculator.py::test_add - AssertionError: expected 5",
        max_attempts=3,
    )
    try:
        assert outcome["status"] == "unresolved"
        assert len(generated) == 1
        assert len(outcome["attempts"]) == 1
        assert outcome["attempts"][0]["validation"]["status"] == "unavailable"
        assert outcome["attempts"][0]["retryable"] is False
        assert outcome["attempts"][0]["patch_application"]["applied"] is True
        assert target.read_text() == original
    finally:
        shutil.rmtree(outcome["report_dir"], ignore_errors=True)


def test_malformed_first_response_is_not_retried_or_applied(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "calculator.py"
    original = "def add(a, b):\n    return a - b\n"
    target.write_text(original)
    monkeypatch.setattr(
        repository_agent,
        "settings",
        replace(
            repository_agent.settings,
            use_langgraph=False,
            history_path=str(tmp_path / "history.json"),
        ),
    )
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    monkeypatch.setattr(
        repository_agent,
        "inspect_repository",
        lambda *args: {
            "files": ["calculator.py"],
            "context": original,
            "project_types": ["python"],
            "file_sizes": {"calculator.py": len(original)},
        },
    )
    generated = []

    def malformed_response(*args):
        generated.append(args)
        return {
            "summary": "Address the test failure",
            "explanation": "No valid response was parsed.",
            "changes": [],
            "files": [],
            "generation_status": "unavailable",
            "generation_error": "malformed_response",
            "note": "Gemini generation unavailable (malformed_response); no patch returned.",
        }

    monkeypatch.setattr(repository_agent, "generate_fix", malformed_response)
    monkeypatch.setattr(
        repository_agent,
        "validate_workspace",
        lambda *args: (_ for _ in ()).throw(
            AssertionError("Validation must not run without a patch")
        ),
    )

    outcome = repository_agent.run_repository_agent(
        str(repo),
        "FAILED tests/test_calculator.py::test_add - AssertionError",
        max_attempts=3,
    )
    try:
        assert outcome["status"] == "unresolved"
        assert len(generated) == 1
        assert len(outcome["attempts"]) == 1
        assert outcome["fix"]["generation_error"] == "malformed_response"
        assert outcome["attempts"][0]["changes"] == []
        assert outcome["attempts"][0]["patch_application"]["applied"] is False
        assert target.read_text() == original
    finally:
        shutil.rmtree(outcome["report_dir"], ignore_errors=True)


def test_unresolved_after_three_attempts_never_reports_validated(tmp_path, monkeypatch):
    repo = tmp_path / "repo"; (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_case.py").write_text("broken")
    monkeypatch.setattr(repository_agent, "settings", replace(repository_agent.settings, use_langgraph=False, history_path=str(tmp_path / "history.json")))
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    generated = []
    def generate_distinct(diagnosis, prompt, context):
        candidate = _candidate(diagnosis, prompt, context)
        candidate["changes"][0]["replacement"] = f"fixed-{len(generated)}"
        generated.append(candidate)
        return candidate
    monkeypatch.setattr(repository_agent, "generate_fix", generate_distinct)
    monkeypatch.setattr(repository_agent, "validate_workspace", lambda *a: {"passed":False, "status":"failed", "checks":[], "details":"still failing"})
    outcome = repository_agent.run_repository_agent(str(repo), "FAILED tests/test_case.py AssertionError")
    try:
        assert outcome["status"] == "unresolved"
        assert len(outcome["attempts"]) == 3
        assert len(generated) == 3
        assert outcome["approval_status"] == "not-eligible"
    finally:
        shutil.rmtree(outcome["report_dir"], ignore_errors=True)

def test_identical_failed_patch_is_rejected_and_stops_retries(tmp_path, monkeypatch):
    repo = tmp_path / "repo"; (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_case.py").write_text("broken")
    monkeypatch.setattr(repository_agent, "settings", replace(repository_agent.settings, use_langgraph=False, history_path=str(tmp_path / "history.json")))
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    generated = []; validations = []
    monkeypatch.setattr(repository_agent, "generate_fix", lambda d, p, c: (generated.append(p) or _candidate(d, p, c)))
    monkeypatch.setattr(repository_agent, "validate_workspace", lambda *args: (
        validations.append(args) or {"passed":False, "status":"failed", "checks":[], "details":"same check still fails"}
    ))

    outcome = repository_agent.run_repository_agent(str(repo), "FAILED tests/test_case.py AssertionError")
    try:
        assert outcome["status"] == "unresolved"
        assert len(generated) == 2
        assert len(validations) == 1
        assert outcome["attempts"][-1]["blocked"]
        assert outcome["attempts"][-1]["fix"]["summary"] == "Repeated failed patch rejected"
        assert outcome["attempts"][-1]["changes"] == []
    finally:
        shutil.rmtree(outcome["report_dir"], ignore_errors=True)

def test_successful_validation_stops_before_another_attempt(tmp_path, monkeypatch):
    repo = tmp_path / "repo"; (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_case.py").write_text("broken")
    monkeypatch.setattr(repository_agent, "settings", replace(repository_agent.settings, use_langgraph=False, history_path=str(tmp_path / "history.json")))
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    generated = []
    monkeypatch.setattr(repository_agent, "generate_fix", lambda d, p, c: (generated.append(p) or _candidate(d, p, c)))
    monkeypatch.setattr(repository_agent, "validate_workspace", lambda *args: {
        "passed":True, "status":"passed", "checks":[], "details":"failure-specific check passed"
    })

    outcome = repository_agent.run_repository_agent(str(repo), "FAILED tests/test_case.py AssertionError")
    try:
        assert outcome["status"] == "validated"
        assert len(generated) == 1
        assert len(outcome["attempts"]) == 1
    finally:
        shutil.rmtree(outcome["report_dir"], ignore_errors=True)

def test_approval_graph_pauses_until_explicit_approval(tmp_path, monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command
    from agents import approval_agent
    from workflow import graph as workflow_graph

    diagnosis = {"category":"test failure", "root_cause":"A test failed"}
    attempt = {"attempt":1, "strategy":"role-based", "reason":"test", "prompt":"prompt",
               "diagnosis":diagnosis, "fix":{"summary":"candidate"},
               "changes":[{"path":"file.py", "original":"old", "replacement":"new"}],
               "diff":"approved diff", "validation":{"passed":True, "checks":[]},
               "patch_application":{"applied":True, "files":["file.py"]}, "blocked":False}
    monkeypatch.setattr(repository_agent, "_investigate_state", lambda state, config=None: {"diagnosis":diagnosis})
    monkeypatch.setattr(repository_agent, "_attempt_state", lambda state, config=None: {
        "history":[attempt], "latest":attempt, "validation":attempt["validation"],
        "fix":attempt["fix"], "changes":attempt["changes"], "diff":attempt["diff"],
    })
    applications = []
    monkeypatch.setattr(approval_agent, "apply_after_approval", lambda outcome: (
        applications.append(outcome) or {"applied":True, "branch":"agent-fix", "files":["file.py"]}
    ))
    graph = workflow_graph.build_repository_graph(3, approval_pause=True, checkpointer=MemorySaver())
    config = {"configurable":{"thread_id":"approval-test"}}
    initial = {"repository":str(tmp_path), "original_state":{}, "session_id":"approval-test",
               "attempt":1, "max_attempts":3, "history":[]}

    interrupted = graph.invoke(initial, config=config)
    assert interrupted.get("__interrupt__")
    assert applications == []

    finished = graph.invoke(Command(resume="approve"), config=config)
    assert finished["remediation_status"] == "applied"
    assert len(applications) == 1

def test_approval_graph_rejection_never_applies_patch(tmp_path, monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command
    from agents import approval_agent
    from workflow import graph as workflow_graph

    diagnosis = {"category":"test failure", "root_cause":"A test failed"}
    attempt = {"attempt":1, "strategy":"role-based", "reason":"test", "prompt":"prompt",
               "diagnosis":diagnosis, "fix":{"summary":"candidate"},
               "changes":[{"path":"file.py", "original":"old", "replacement":"new"}],
               "diff":"approved diff", "validation":{"passed":True, "checks":[]},
               "patch_application":{"applied":True, "files":["file.py"]}, "blocked":False}
    monkeypatch.setattr(repository_agent, "_investigate_state", lambda state, config=None: {"diagnosis":diagnosis})
    monkeypatch.setattr(repository_agent, "_attempt_state", lambda state, config=None: {
        "history":[attempt], "latest":attempt, "validation":attempt["validation"],
        "fix":attempt["fix"], "changes":attempt["changes"], "diff":attempt["diff"],
    })
    applications = []
    monkeypatch.setattr(approval_agent, "apply_after_approval", lambda outcome: applications.append(outcome))
    graph = workflow_graph.build_repository_graph(3, approval_pause=True, checkpointer=MemorySaver())
    config = {"configurable":{"thread_id":"approval-rejection-test"}}
    initial = {"repository":str(tmp_path), "original_state":{}, "session_id":"approval-rejection-test",
               "attempt":1, "max_attempts":3, "history":[]}

    interrupted = graph.invoke(initial, config=config)
    assert interrupted.get("__interrupt__")
    finished = graph.invoke(Command(resume="reject"), config=config)
    assert finished["remediation_status"] == "rejected"
    assert applications == []

def test_approval_graph_does_not_interrupt_for_failed_or_unapplied_candidate(tmp_path, monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver
    from agents import approval_agent
    from workflow import graph as workflow_graph

    diagnosis = {"category":"test failure", "root_cause":"A test failed"}
    attempt = {"attempt":1, "strategy":"role-based", "reason":"test", "prompt":"prompt",
               "diagnosis":diagnosis, "fix":{"summary":"candidate"},
               "changes":[{"path":"file.py", "original":"old", "replacement":"new"}],
               "diff":"candidate diff", "validation":{"passed":False, "checks":[]},
               "patch_application":{"applied":True, "files":["file.py"]}, "blocked":True}
    monkeypatch.setattr(repository_agent, "_investigate_state", lambda state, config=None: {"diagnosis":diagnosis})
    monkeypatch.setattr(repository_agent, "_attempt_state", lambda state, config=None: {
        "history":[attempt], "latest":attempt, "validation":attempt["validation"],
        "fix":attempt["fix"], "changes":attempt["changes"], "diff":attempt["diff"],
    })
    monkeypatch.setattr(approval_agent, "apply_after_approval", lambda outcome: (_ for _ in ()).throw(
        AssertionError("Approval must not apply a failed candidate")
    ))
    graph = workflow_graph.build_repository_graph(3, approval_pause=True, checkpointer=MemorySaver())
    config = {"configurable":{"thread_id":"failed-validation-test"}}
    initial = {"repository":str(tmp_path), "original_state":{}, "session_id":"failed-validation-test",
               "attempt":1, "max_attempts":3, "history":[]}
    finished = graph.invoke(initial, config=config)
    assert not finished.get("__interrupt__")

    attempt["validation"] = {"passed":True, "checks":[]}
    attempt["patch_application"] = {"applied":False, "files":[]}
    config = {"configurable":{"thread_id":"unapplied-patch-test"}}
    finished = graph.invoke(initial, config=config)
    assert not finished.get("__interrupt__")

    attempt["patch_application"] = {"applied":True, "files":[]}
    attempt["changes"] = []
    config = {"configurable":{"thread_id":"no-patch-test"}}
    finished = graph.invoke(initial, config=config)
    assert not finished.get("__interrupt__")

def test_offline_no_patch_stops_without_repeating_attempts(tmp_path, monkeypatch):
    repo = tmp_path / "repo"; repo.mkdir()
    monkeypatch.setattr(repository_agent, "settings", replace(repository_agent.settings, use_langgraph=False))
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    monkeypatch.setattr(repository_agent, "generate_fix", lambda *args: {"summary":"No patch generator configured", "explanation":"", "changes":[], "files":[], "model":"offline-rules", "note":"No GEMINI_API_KEY configured."})
    monkeypatch.setattr(repository_agent, "validate_workspace", lambda *args: (_ for _ in ()).throw(AssertionError("Validation should not run without a patch")))
    outcome = repository_agent.run_repository_agent(str(repo), "ERROR: No matching distribution found for example-package")
    try:
        assert outcome["status"] == "unresolved"
        assert len(outcome["attempts"]) == 1
        assert outcome["validation"]["status"] == "unavailable"
        assert outcome["approval_status"] == "not-eligible"
    finally: shutil.rmtree(outcome["report_dir"], ignore_errors=True)

def test_ambiguous_failure_stops_before_fix_generation_or_validation(tmp_path, monkeypatch):
    repo = tmp_path / "repo"; repo.mkdir()
    monkeypatch.setattr(repository_agent, "settings", replace(repository_agent.settings, use_langgraph=False))
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    monkeypatch.setattr(repository_agent, "generate_fix", lambda *args: (_ for _ in ()).throw(AssertionError("Fix generation must be gated")))
    monkeypatch.setattr(repository_agent, "validate_workspace", lambda *args: (_ for _ in ()).throw(AssertionError("Validation must not run without a patch")))
    events = []

    outcome = repository_agent.run_repository_agent(str(repo), "ERROR: Build failed due to missing dependency.", on_event=events.append)
    try:
        assert outcome["status"] == "unresolved"
        assert outcome["diagnosis"]["category"] == "ambiguous"
        assert outcome["attempts"][0]["strategy"] == "not-run"
        assert outcome["fix"]["changes"] == []
        assert outcome["validation"]["status"] == "not_run"
        assert any("Remediation skipped" in event for event in events)
    finally:
        shutil.rmtree(outcome["report_dir"], ignore_errors=True)

def test_dependency_scenario_patch_is_checked_on_copy(tmp_path, monkeypatch):
    repo = tmp_path / "repo"; repo.mkdir()
    manifest = repo / "requirements.txt"; manifest.write_text("imaginary-lib==99.9\n")
    monkeypatch.setattr(repository_agent, "settings", replace(repository_agent.settings, use_langgraph=False))
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    monkeypatch.setattr(repository_agent, "generate_fix", lambda d, p, c: {"summary":"Correct dependency version", "explanation":"Use the available declared version", "changes":[{"path":"requirements.txt", "original":"imaginary-lib==99.9", "replacement":"imaginary-lib==1.0"}], "model":"mock"})
    def validate(workspace, diagnosis, log, files):
        content = (Path(workspace) / "requirements.txt").read_text()
        passed = "imaginary-lib==1.0" in content
        return {"passed":passed, "status":"passed" if passed else "failed", "checks":[{"name":"dependency validation", "status":"passed" if passed else "failed", "passed":passed, "details":"mocked offline package check"}], "details":"dependency verified" if passed else "dependency remains incorrect"}
    monkeypatch.setattr(repository_agent, "validate_workspace", validate)
    outcome = repository_agent.run_repository_agent(str(repo), "ERROR: No matching distribution found for imaginary-lib==99.9")
    try:
        assert outcome["status"] == "validated"
        assert manifest.read_text() == "imaginary-lib==99.9\n"
        assert "imaginary-lib==1.0" in outcome["diff"]
    finally: shutil.rmtree(outcome["report_dir"], ignore_errors=True)

def test_workflow_yaml_scenario_requires_valid_yaml_patch(tmp_path, monkeypatch):
    repo = tmp_path / "repo"; workflow = repo / ".github" / "workflows" / "ci.yml"
    workflow.parent.mkdir(parents=True)
    original = "name: CI\njobs:\n  build:\n    runs-on ubuntu-latest\n    steps: []\n"
    replacement = "name: CI\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps: []\n"
    with workflow.open("w", newline="") as stream: stream.write(original)
    monkeypatch.setattr(repository_agent, "settings", replace(repository_agent.settings, use_langgraph=False))
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    monkeypatch.setattr("tools.validation_tools._docker_available", lambda image: (True, "ready"))
    monkeypatch.setattr("tools.validation_tools._ensure_image", lambda image: (True, "image available"))
    monkeypatch.setattr(repository_agent, "generate_fix", lambda d, p, c: {"summary":"Fix workflow key syntax", "explanation":"Add the missing YAML colon", "changes":[{"path":".github/workflows/ci.yml", "original":original, "replacement":replacement}], "model":"mock"})
    outcome = repository_agent.run_repository_agent(str(repo), "Invalid workflow file: mapping values are not allowed here")
    try:
        assert outcome["diagnosis"]["category"] == "yaml/configuration"
        assert outcome["diagnosis"]["workflow"] is not None
        assert outcome["status"] == "validated", outcome["validation"]
        assert any(item["name"] == "original failure verification" and item["passed"] for item in outcome["validation"]["checks"])
        assert workflow.read_text() == original
    finally: shutil.rmtree(outcome["report_dir"], ignore_errors=True)

def test_same_file_changes_validate_as_one_file_and_leave_repository_unchanged(
    tmp_path, monkeypatch
):
    repo = tmp_path / "repo"
    target = repo / "tests" / "test_case.py"
    target.parent.mkdir(parents=True)
    original = "first middle last"
    target.write_text(original)
    validation_files = []
    monkeypatch.setattr(
        repository_agent,
        "settings",
        replace(
            repository_agent.settings,
            use_langgraph=False,
            history_path=str(tmp_path / "history.json"),
        ),
    )
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    monkeypatch.setattr(
        repository_agent,
        "inspect_repository",
        lambda *args: {
            "files": ["tests/test_case.py"],
            "context": "first middle last",
            "project_types": ["python"],
            "file_sizes": {"tests/test_case.py": len(original)},
        },
    )
    monkeypatch.setattr(
        repository_agent,
        "generate_fix",
        lambda *args: {
            "summary": "Update independent values",
            "explanation": "Apply the edits to their exact source text.",
            "changes": [
                {"path": "tests/test_case.py", "original": "first", "replacement": "a longer first"},
                {"path": "tests/test_case.py", "original": "middle", "replacement": "m"},
                {"path": "tests/test_case.py", "original": "last", "replacement": "end"},
            ],
            "model": "mock",
        },
    )

    def validate(workspace, diagnosis, log, files):
        validation_files.extend(files)
        assert (Path(workspace) / "tests/test_case.py").read_text() == "a longer first m end"
        return {"passed": True, "status": "passed", "checks": [], "details": "checks passed"}

    monkeypatch.setattr(repository_agent, "validate_workspace", validate)

    outcome = repository_agent.run_repository_agent(
        str(repo),
        "FAILED tests/test_case.py AssertionError",
        max_attempts=1,
    )
    try:
        assert outcome["status"] == "validated"
        assert validation_files == ["tests/test_case.py"]
        assert outcome["attempts"][0]["patch_application"]["files"] == [
            "tests/test_case.py"
        ]
        assert len(outcome["changes"]) == 3
        assert target.read_text() == original
    finally:
        shutil.rmtree(outcome["report_dir"], ignore_errors=True)


def test_rejected_same_file_changes_leave_repository_unchanged(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    target = repo / "tests" / "test_case.py"
    target.parent.mkdir(parents=True)
    original = "alpha beta gamma"
    target.write_text(original)
    monkeypatch.setattr(
        repository_agent,
        "settings",
        replace(
            repository_agent.settings,
            use_langgraph=False,
            history_path=str(tmp_path / "history.json"),
        ),
    )
    monkeypatch.setattr(repository_agent, "_record_history", lambda outcome: None)
    monkeypatch.setattr(
        repository_agent,
        "inspect_repository",
        lambda *args: {
            "files": ["tests/test_case.py"],
            "context": original,
            "project_types": ["python"],
            "file_sizes": {"tests/test_case.py": len(original)},
        },
    )
    monkeypatch.setattr(
        repository_agent,
        "generate_fix",
        lambda *args: {
            "summary": "Conflicting changes",
            "explanation": "These source spans overlap.",
            "changes": [
                {"path": "tests/test_case.py", "original": "alpha beta", "replacement": "x"},
                {"path": "tests/test_case.py", "original": "beta gamma", "replacement": "y"},
            ],
            "model": "mock",
        },
    )
    monkeypatch.setattr(
        repository_agent,
        "validate_workspace",
        lambda *args: (_ for _ in ()).throw(
            AssertionError("Validation must not run after patch rejection")
        ),
    )

    outcome = repository_agent.run_repository_agent(
        str(repo),
        "FAILED tests/test_case.py AssertionError",
        max_attempts=1,
    )
    try:
        assert outcome["status"] == "unresolved"
        assert not outcome["attempts"][0]["patch_application"]["applied"]
        assert "overlapping" in outcome["attempts"][0]["patch_application"]["error"]
        assert target.read_text() == original
    finally:
        shutil.rmtree(outcome["report_dir"], ignore_errors=True)
