import re
from tools.log_parser import extract_errors, extract_test_failure_context
from tools.yaml_parser import inspect_workflow

CUES = {
 "dependency": ("no matching distribution", "could not find a version", "modulenotfounderror", "cannot find module", "missing dependency", "dependency not found", "npm err!", "unable to resolve dependency"),
 "yaml/configuration": ("yaml", "mapping values are not allowed", "while parsing", "invalid workflow", "unexpected value", "the workflow is not valid"),
 "test failure": ("assertionerror", "test case failed", "tests failed", "check failed", "no tests ran", "collected 0 items", "error collecting", "short test summary info"),
 "build error": ("syntaxerror", "compilation", "build failed", "cannot compile", "docker image build failed")}

def investigate(log: str, workflow_text: str = "", repository_context: dict | None = None) -> dict:
    errors = extract_errors(log)
    test_context = extract_test_failure_context(log)
    combined = "\n".join([*test_context, *errors]).lower()
    failure_detail_missing = False
    pytest_command_failed = ("pytest" in log.lower()
                             and bool(re.search(r"(?:process completed with )?exit code\s+[1-9]", log, re.I)))
    empty_project = False
    no_failure_detected = False
    success_summary = re.search(r"=+\s*(?P<summary>[^\r\n]*\b\d+\s+passed\b[^\r\n]*?)\s*=+\s*$", log, re.I | re.M)
    yaml_info = inspect_workflow(workflow_text) if workflow_text else None
    if yaml_info and not yaml_info["valid"]:
        category, root, evidence, confidence = "yaml/configuration", "Workflow YAML is syntactically invalid.", [yaml_info["error"]], 0.98
    elif success_summary and not test_context and not pytest_command_failed:
        category = "unknown"
        root = f"No test failure was detected in the supplied run log: pytest reports {success_summary.group('summary').strip()}. Select the failed Actions run to investigate its failure."
        evidence = [success_summary.group(0).strip()]
        confidence = 0.95
        no_failure_detected = True
    else:
        matches = {cat: [cue for cue in cues if cue in combined] for cat, cues in CUES.items()}
        if pytest_command_failed and not matches["test failure"]:
            matches["test failure"].append("pytest command exited unsuccessfully")
        active = [cat for cat, cues in matches.items() if cues]
        evidence = list(dict.fromkeys([*test_context, *errors]))[:8] if matches["test failure"] else errors[:8]
        if len(active) > 1:
            category, root, confidence = "ambiguous", "The log contains evidence for multiple failure areas; it does not establish which step failed first or which error caused the others.", 0.35
        elif not active:
            category, root, confidence = "unknown", "Insufficient error evidence to identify a root cause.", 0.2
        else:
            category = active[0]
            score = len(matches[category])
            if category == "dependency": root = "A required package or module could not be resolved or installed."
            elif category == "yaml/configuration": root = "A workflow configuration or YAML structure is invalid."
            elif category == "test failure":
                if "no tests ran" in combined or "collected 0 items" in combined:
                    root = "Pytest discovered no tests for the configured test target and exited with code 5. The workflow's pytest command or test file layout needs to match the repository."
                    evidence = [line for line in errors if any(term in line.lower() for term in ("pytest", "collected 0 items", "no tests ran", "exit code 5"))] or evidence
                    repo = repository_context or {}
                    files = repo.get("files", [])
                    sizes = repo.get("file_sizes", {})
                    test_modules = [p for p in files if "/tests/" in f"/{str(p).lower().strip('/')}/"
                                    and str(p).lower().endswith(".py")
                                    and (str(p).lower().rsplit("/", 1)[-1].startswith("test_") or str(p).lower().endswith("_test.py"))]
                    source_modules = [p for p in files if str(p).lower().startswith("src/") and str(p).lower().endswith(".py")
                                      and str(p).lower().rsplit("/", 1)[-1] != "__init__.py"]
                    if test_modules and source_modules and all(sizes.get(p) == 0 for p in test_modules + source_modules):
                        root = "Pytest collected zero tests because the discovered test modules and inspected src/ implementation modules are all empty files. This repository has no implemented behavior or tests to run yet."
                        empty_project = True
                elif not test_context:
                    root = "The pytest command appears to have failed, but the supplied log does not include a failing test name, assertion, or traceback."
                    failure_detail_missing = True
                else:
                    root = "A test assertion or test command failed."
            else: root = "A build or compilation step failed; inspect the first compiler/build error."
            confidence = min(.92, .48 + .12 * score + .04 * min(len(evidence), 3))
    repo = repository_context or {}
    repository_evidence = [f"Repository file inspected: {p}" for p in repo.get("files", [])
                           if p.lower().endswith(("requirements.txt", "pyproject.toml", "package.json", ".yml", ".yaml"))][:8]
    if category == "test failure" and "all empty files" in root:
        repository_evidence.append("Repository inspection confirmed the test and implementation modules are zero bytes.")
    if no_failure_detected:
        missing = ["The GitHub Actions log from the failed run; this log shows the pytest suite passed"]
    elif category == "ambiguous":
        missing = ["The exact failed workflow step and its complete output", "Whether dependency installation, build, or tests failed first", "Dependency manifest and runtime versions"]
    elif category == "unknown" or not errors:
        if "pytest" in log.lower():
            missing = ["The failed test name", "Its assertion or traceback output", "The pytest process exit code"]
        else:
            missing = ["Relevant failure log lines", "Failing workflow step", "Dependency and runtime versions"]
    elif failure_detail_missing:
        missing = ["The failed test name and its assertion output", "The surrounding traceback or pytest short test summary"]
    elif category == "test failure" and ("no tests ran" in combined or "collected 0 items" in combined):
        if "all empty files" in root:
            missing = ["Implement the application code described by the project before adding behavior tests", "Add meaningful pytest tests under tests/ once application behavior exists"]
        else:
            missing = ["Confirm whether tests exist under the workflow's configured test directory", "If tests are stored elsewhere, update the pytest target; otherwise add pytest-discoverable test files"]
    else:
        missing = []
    return {"category": category, "root_cause": root, "evidence": evidence + repository_evidence, "confirmed_evidence": evidence,
            "repository_evidence": repository_evidence,
            "build_subtype": "syntax" if any(term in combined for term in ("syntaxerror", "syntax error", "compilation error")) else "build",
            "assumptions": [root] if category not in ("unknown", "ambiguous") else [], "confidence": confidence,
            "empty_project": empty_project,
            "failure_detail_missing": failure_detail_missing,
            "no_failure_detected": no_failure_detected,
            "missing_information": missing,
            "workflow": yaml_info, "repository_files": repo.get("files", []), "project_types": repo.get("project_types", ["unknown"])}
