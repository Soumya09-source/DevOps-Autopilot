"""Static checks plus allowlisted repository checks inside Docker only.

Repository-defined commands never execute on the host. Docker runs without
network access, as a non-root user, with resource ceilings and only the
disposable workspace mounted.
"""

import configparser
import json
import os
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from config import settings
from tools.security_utils import redact_secrets
from tools.yaml_parser import inspect_workflow


_OUTPUT_LIMIT = 8000
_PYTEST_PROBE_COMMAND = ["python", "-c", "import pytest; print('pytest_available')"]
DEFAULT_PYTHON_VALIDATION_IMAGE = "devops-agent-python-validation:3.12-pytest-8.3.5"


def _normalized_platform(value: str) -> str | None:
    parts = value.strip().lower().split("/", 1)
    if len(parts) != 2 or not all(parts):
        return None
    operating_system, architecture = parts
    architecture = {
        "aarch64": "arm64",
        "x86_64": "amd64",
        "x86-64": "amd64",
    }.get(architecture, architecture)
    return f"{operating_system}/{architecture}"


def _docker_platform() -> str | None:
    try:
        result = subprocess.run(
            ["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    return _normalized_platform(result.stdout)


def _check(name: str, status: str, details: str = "") -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "passed": status == "passed",
        "details": redact_secrets(str(details)),
    }


def _docker_available(image: str | None = None) -> tuple[bool, str]:
    if not shutil.which("docker"):
        return False, "Docker unavailable: Docker CLI is not installed."
    try:
        result = subprocess.run(
            ["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"Docker unavailable: {redact_secrets(str(exc))}"
    if result.returncode:
        detail = (result.stderr or result.stdout or "Docker daemon is not responding.").strip()
        return False, f"Docker unavailable: {redact_secrets(detail)[:1000]}"
    docker_platform = _normalized_platform(result.stdout)
    if not docker_platform:
        return False, "Docker unavailable: could not determine the daemon platform."
    return True, f"Docker daemon is available ({docker_platform})."


def _auto_pull_enabled() -> bool:
    configured = os.getenv("DEVOPS_AGENT_AUTO_PULL_IMAGES")
    if configured is None:
        return settings.auto_pull_images
    return configured.strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _ensure_image(
    image: str, auto_pull: bool | None = None, expected_platform: str | None = None
) -> tuple[bool, str]:
    if not image or image.startswith("-") or any(char.isspace() for char in image):
        return False, "Docker image reference is invalid."
    expected_platform = _normalized_platform(expected_platform or "") or _docker_platform()
    if not expected_platform:
        return False, "Docker image unavailable: could not determine the daemon platform."
    try:
        inspected = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"Docker image inspection failed: {redact_secrets(str(exc))}"
    local_platform = _normalized_platform(inspected.stdout) if inspected.returncode == 0 else None
    if local_platform == expected_platform:
        return True, f"Docker image {image} is available locally for {expected_platform}."

    should_pull = _auto_pull_enabled() if auto_pull is None else auto_pull
    if not should_pull:
        if local_platform:
            return (
                False,
                f"Docker image {image} is {local_platform}; daemon requires {expected_platform}, "
                "and automatic image pulls are disabled.",
            )
        return (
            False,
            f"Docker image {image} is not present for {expected_platform}; "
            "automatic image pulls are disabled.",
        )

    try:
        pulled = subprocess.run(
            ["docker", "pull", "--platform", expected_platform, image],
            capture_output=True,
            text=True,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"Docker image pull failed: {redact_secrets(str(exc))}"
    if pulled.returncode:
        detail = (pulled.stderr or pulled.stdout or "Docker pull returned a non-zero exit code.").strip()
        return False, f"Docker image pull failed (exit code {pulled.returncode}): {redact_secrets(detail)[:2000]}"
    try:
        verified = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"Docker image verification failed after pull: {redact_secrets(str(exc))}"
    pulled_platform = _normalized_platform(verified.stdout) if verified.returncode == 0 else None
    if pulled_platform != expected_platform:
        return (
            False,
            f"Docker image pull did not provide the required platform {expected_platform}.",
        )
    return True, f"Docker image {image} was pulled and verified for {expected_platform}."


def _decoded_output(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _container(
    workspace: str | Path,
    image: str,
    args: list[str],
    timeout: int = 180,
) -> dict[str, Any]:
    root = Path(workspace).resolve()
    dependency_root = root.parent / f"{root.name}-validation-site"
    dependency_root.mkdir(mode=0o700, exist_ok=True)
    uid, gid = (os.getuid(), os.getgid()) if hasattr(os, "getuid") else (65532, 65532)
    if uid == 0:
        dependency_root.chown(65532, 65532)
    container_user = f"{uid}:{gid}" if uid != 0 else "65532:65532"
    with tempfile.TemporaryDirectory(prefix="devops-agent-docker-") as temp_dir:
        cidfile = Path(temp_dir) / "container-id"
        container_name = f"devops-agent-validation-{uuid.uuid4().hex}"
        command = [
            "docker",
            "run",
            "--pull=never",
            "--rm",
            "--cidfile",
            str(cidfile),
            "--name",
            container_name,
            "--network",
            "none",
            "--memory",
            "1g",
            "--cpus",
            "1",
            "--pids-limit",
            "128",
            "--read-only",
            "--user",
            container_user,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=256m",
            "--env",
            "HOME=/tmp",
            "--env",
            "CI=true",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--env",
            "PYTHONPATH=/workspace",
            "--env",
            "PYTHONUSERBASE=/validation-dependencies",
            "--env",
            "PYTHONPYCACHEPREFIX=/tmp/pycache",
            "--mount",
            f"type=bind,source={root},target=/workspace,readonly",
            "--mount",
            f"type=bind,source={dependency_root},target=/validation-dependencies",
            "--workdir",
            "/workspace",
            image,
            *args,
        ]
        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            stdout = redact_secrets(_decoded_output(proc.stdout)[-_OUTPUT_LIMIT:])
            stderr = redact_secrets(_decoded_output(proc.stderr)[-_OUTPUT_LIMIT:])
            return {
                "status": "passed" if proc.returncode == 0 else "failed",
                "exit_code": proc.returncode,
                "stdout": stdout,
                "stderr": stderr,
                "details": "",
            }
        except subprocess.TimeoutExpired as exc:
            stdout = redact_secrets(_decoded_output(exc.stdout)[-_OUTPUT_LIMIT:])
            stderr = redact_secrets(_decoded_output(exc.stderr)[-_OUTPUT_LIMIT:])
            cleanup_detail = ""
            try:
                container_id = cidfile.read_text(encoding="utf-8").strip()
            except OSError:
                container_id = container_name
            container_id = container_id or container_name
            if container_id:
                try:
                    cleanup = subprocess.run(
                        ["docker", "rm", "--force", container_id],
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    if cleanup.returncode:
                        cleanup_output = cleanup.stderr or cleanup.stdout or ""
                        if "no such container" not in cleanup_output.lower():
                            cleanup_detail = redact_secrets(
                                cleanup_output or "Docker could not confirm container cleanup."
                            )[:1000]
                except (OSError, subprocess.TimeoutExpired) as cleanup_error:
                    cleanup_detail = redact_secrets(str(cleanup_error))[:1000]
            return {
                "status": "failed",
                "exit_code": 124,
                "stdout": stdout,
                "stderr": stderr,
                "details": f"Timed out after {timeout}s."
                + (f" Container cleanup warning: {cleanup_detail}" if cleanup_detail else ""),
            }
        except OSError as exc:
            return {
                "status": "unavailable",
                "exit_code": None,
                "stdout": "",
                "stderr": "",
                "details": f"Docker command could not execute: {redact_secrets(str(exc))}",
            }


def _execution_check(name: str, result: dict[str, Any], command: list[str]) -> dict[str, Any]:
    detail_parts = [f"Command: {' '.join(command)}", f"Exit code: {result['exit_code']}"]
    if result.get("details"):
        detail_parts.append(result["details"])
    return {
        **_check(name, result["status"], "\n".join(detail_parts)),
        "exit_code": result["exit_code"],
        "stdout": result["stdout"],
        "stderr": result["stderr"],
    }


def validate_workspace(
    workspace: str | Path,
    diagnosis: dict,
    original_log: str = "",
    changed_files: list[str] | None = None,
) -> dict[str, Any]:
    root = Path(workspace).resolve()
    checks: list[dict[str, Any]] = []
    config_files = [
        path
        for path in root.rglob("*")
        if path.is_file()
        and ".git" not in path.parts
        and not any(
            excluded in path.parts
            for excluded in ("node_modules", ".venv", ".devops-agent-venv", "venv")
        )
        and path.stat().st_size < 200_000
        and path.suffix.lower() in (".yml", ".yaml", ".json", ".toml", ".ini", ".cfg", ".xml")
    ]
    config_ok = True
    for path in config_files:
        try:
            content = path.read_text(encoding="utf-8")
            suffix = path.suffix.lower()
            if suffix in (".yml", ".yaml"):
                item = inspect_workflow(content)
                ok, detail = item["valid"], item.get("error") or "YAML parses."
            elif suffix == ".json":
                json.loads(content)
                ok, detail = True, "JSON parses."
            elif suffix == ".toml":
                try:
                    import tomllib
                except ImportError:
                    import tomli as tomllib
                tomllib.loads(content)
                ok, detail = True, "TOML parses."
            elif suffix in (".ini", ".cfg"):
                parser = configparser.ConfigParser(interpolation=None)
                parser.read_string(content)
                ok, detail = True, "INI configuration parses."
            else:
                ET.fromstring(content)
                ok, detail = True, "XML parses."
        except (OSError, UnicodeError, ValueError, ET.ParseError, configparser.Error, ImportError) as exc:
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        config_ok = config_ok and ok
        checks.append(
            _check(
                f"configuration: {path.relative_to(root).as_posix()}",
                "passed" if ok else "failed",
                detail,
            )
        )
    if not config_files:
        checks.append(_check("configuration syntax", "skipped", "No supported configuration files were found."))

    node = (root / "package.json").is_file()
    image = (
        os.getenv("DEVOPS_AGENT_NODE_IMAGE", "node:22-slim")
        if node
        else os.getenv("DEVOPS_AGENT_PYTHON_IMAGE", DEFAULT_PYTHON_VALIDATION_IMAGE)
    )
    docker_ok, docker_note = _docker_available(image)
    checks.append(_check("Docker availability", "passed" if docker_ok else "unavailable", docker_note))
    if docker_ok:
        image_ok, image_note = _ensure_image(image)
        checks.append(_check("Docker image", "passed" if image_ok else "unavailable", image_note))
    else:
        image_ok = False
        checks.append(
            _check(
                "Docker image",
                "unavailable",
                f"Image availability was not checked because {docker_note}",
            )
        )
    container_ready = docker_ok and image_ok
    container_note = docker_note if not docker_ok else image_note

    manifests = [
        root / "requirements.txt",
        root / "pyproject.toml",
        root / "package.json",
        root / "package-lock.json",
        root / "yarn.lock",
        root / "pnpm-lock.yaml",
    ]
    has_manifest = any(path.exists() for path in manifests)
    dependency_command = None
    prefer_node = node and ("npm" in original_log.lower() or not (root / "requirements.txt").exists())
    if prefer_node and (root / "package-lock.json").exists():
        dependency_command = ["npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"]
    elif not prefer_node and (root / "requirements.txt").exists():
        dependency_command = [
            "python",
            "-m",
            "pip",
            "install",
            "--user",
            "--disable-pip-version-check",
            "--no-index",
            "--no-build-isolation",
            "-r",
            "requirements.txt",
        ]
    elif not prefer_node and (root / "pyproject.toml").exists():
        dependency_command = [
            "python",
            "-m",
            "pip",
            "install",
            "--user",
            "--disable-pip-version-check",
            "--no-index",
            "--no-build-isolation",
            ".",
        ]

    if dependency_command and container_ready:
        dependency_result = _container(root, image, dependency_command, timeout=240)
        checks.append(_execution_check("dependency installation", dependency_result, dependency_command))
    elif dependency_command:
        dependency_result = {
            "status": "unavailable",
            "exit_code": None,
            "stdout": "",
            "stderr": "",
            "details": container_note,
        }
        checks.append(_execution_check("dependency installation", dependency_result, dependency_command))
    else:
        dependency_result = {
            "status": "skipped",
            "exit_code": None,
            "stdout": "",
            "stderr": "",
            "details": "",
        }
        reason = (
            "No supported lockfile or dependency manifest command was found; network installs are disabled."
            if has_manifest
            else "No supported dependency manifest found."
        )
        checks.append(_check("dependency installation", "skipped", reason))

    syntax_command = build_command = test_command = None
    python_project = False
    if node:
        try:
            package = json.loads((root / "package.json").read_text(encoding="utf-8"))
            scripts = package.get("scripts", {})
            if isinstance(scripts, dict):
                if "build" in scripts:
                    build_command = ["npm", "run", "build", "--if-present"]
                if "test" in scripts:
                    test_command = ["npm", "test"]
        except (OSError, UnicodeError, ValueError, AttributeError):
            pass
    elif any(path.suffix == ".py" for path in root.rglob("*.py")):
        python_project = True
        syntax_command = ["python", "-m", "compileall", "-q", "."]
        if (root / "pyproject.toml").exists() or (root / "setup.py").exists():
            build_command = ["python", "-m", "build", "--no-isolation"]
        if (
            (root / "pytest.ini").exists()
            or (root / "pyproject.toml").exists()
            or (root / "tox.ini").exists()
            or (root / "setup.cfg").exists()
            or any((root / directory).is_dir() for directory in ("tests", "test"))
            or any(root.glob("test_*.py"))
        ):
            test_command = ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]

    execution_results: dict[str, dict[str, Any]] = {}
    for label, command in (
        ("Python syntax", syntax_command),
        ("build", build_command),
        ("tests", test_command),
    ):
        if not command:
            checks.append(_check(label, "skipped", "No applicable allowlisted command was detected."))
            execution_results[label] = {"status": "skipped", "passed": False}
        elif not container_ready:
            if label == "tests" and python_project:
                checks.append(
                    _check(
                        "pytest availability",
                        "unavailable",
                        f"pytest availability could not be checked because {container_note}",
                    )
                )
            execution_results[label] = {"status": "unavailable", "passed": False}
            checks.append(_check(label, "unavailable", container_note))
        elif label == "tests" and python_project:
            pytest_probe = _container(root, image, _PYTEST_PROBE_COMMAND, timeout=30)
            probe_output = f"{pytest_probe.get('stdout', '')}\n{pytest_probe.get('stderr', '')}"
            pytest_available = (
                pytest_probe["status"] == "passed"
                and "pytest_available" in pytest_probe.get("stdout", "").splitlines()
            )
            if pytest_available:
                checks.append(
                    _check(
                        "pytest availability",
                        "passed",
                        "pytest is importable in the configured Python validation container.",
                    )
                )
                result = _container(root, image, command)
            else:
                missing = (
                    "No module named pytest" in probe_output
                    or "No module named 'pytest'" in probe_output
                )
                diagnostic = (
                    "pytest is missing from the configured Python validation environment; "
                    "repository tests were not run. Add pytest to the image or supported offline "
                    "dependencies. Network installation is disabled."
                    if missing
                    else "pytest availability could not be verified in the configured Python "
                    "validation environment; repository tests were not run."
                )
                availability_check = {
                    **_check("pytest availability", "unavailable", diagnostic),
                    "exit_code": pytest_probe.get("exit_code"),
                    "stdout": pytest_probe.get("stdout", ""),
                    "stderr": pytest_probe.get("stderr", ""),
                }
                checks.append(availability_check)
                result = {
                    "status": "unavailable",
                    "exit_code": None,
                    "stdout": "",
                    "stderr": "",
                    "details": diagnostic,
                }
            execution_results[label] = result
            checks.append(_execution_check(label, result, command))
        else:
            result = _container(root, image, command)
            execution_results[label] = result
            checks.append(_execution_check(label, result, command))

    relevant = diagnosis.get("category", "unknown")
    build_result = execution_results.get("build", {"status": "skipped", "passed": False})
    syntax_result = execution_results.get("Python syntax", {"status": "skipped", "passed": False})
    test_result = execution_results.get("tests", {"status": "skipped", "passed": False})
    if relevant == "yaml/configuration":
        touched = any(str(file).lower().endswith((".yml", ".yaml")) for file in changed_files or [])
        resolved = bool(touched and config_ok)
        verify_status = "passed" if resolved else "failed"
        detail = "Changed workflow/config YAML parses successfully." if resolved else "No changed workflow YAML was successfully checked."
    elif relevant == "dependency":
        resolved = dependency_result["status"] == "passed"
        verify_status = dependency_result["status"] if not resolved else "passed"
        detail = (
            "Offline dependency installation passed in the isolated container."
            if resolved
            else "Dependency installation did not pass in the isolated container."
        )
    elif relevant == "build error":
        relevant_result = syntax_result if diagnosis.get("build_subtype") == "syntax" else build_result
        resolved = relevant_result.get("status") == "passed"
        verify_status = relevant_result.get("status", "failed") if not resolved else "passed"
        detail = (
            f"{'Python syntax' if diagnosis.get('build_subtype') == 'syntax' else 'Build'} check passed in the isolated container."
            if resolved
            else "Relevant build check did not pass or was unavailable."
        )
    elif relevant == "test failure":
        resolved = test_result.get("status") == "passed"
        verify_status = test_result.get("status", "failed") if not resolved else "passed"
        if resolved:
            detail = "Repository test suite passed in the isolated container."
        elif test_result.get("status") == "unavailable" and test_result.get("details"):
            detail = test_result["details"]
        else:
            detail = "Repository tests did not pass in the isolated container."
    else:
        resolved, verify_status = False, "unavailable"
        detail = "Failure category is unknown; no failure-specific check can confirm resolution."
    checks.append(_check("original failure verification", verify_status, detail))

    applicable_execution = [
        execution_results[label]
        for label, command in (
            ("Python syntax", syntax_command),
            ("build", build_command),
            ("tests", test_command),
        )
        if command is not None
    ]
    dependency_ok = (
        dependency_result["status"] == "passed"
        if dependency_command is not None
        else True
    )
    execution_ok = all(result.get("status") == "passed" for result in applicable_execution)
    passed = docker_ok and image_ok and config_ok and dependency_ok and execution_ok and resolved
    if passed:
        status = "passed"
    elif (
        not docker_ok
        or not image_ok
        or verify_status == "unavailable"
        or any(result.get("status") == "unavailable" for result in applicable_execution)
        or (dependency_command is not None and dependency_result["status"] == "unavailable")
    ):
        status = "unavailable"
    elif verify_status == "skipped" or any(
        result.get("status") == "skipped" for result in applicable_execution
    ):
        status = "incomplete"
    else:
        status = "failed"
    report = {
        "passed": passed,
        "status": status,
        "checks": checks,
        "details": (
            "All required checks passed and original failure was verified."
            if passed
            else "Fix is not fully verified. Review per-level results; no original-repository application is permitted."
        ),
    }
    return report


def validate(
    diagnosis: dict,
    workflow_text: str = "",
    run_tests: bool = False,
    trusted_test_dir: str | None = None,
) -> dict[str, Any]:
    """Backward-compatible static-only interface; never calls a result fully verified."""
    checks = []
    if workflow_text:
        result = inspect_workflow(workflow_text)
        checks.append(
            _check(
                "workflow YAML syntax",
                "passed" if result["valid"] else "failed",
                result.get("error") or "YAML parses successfully.",
            )
        )
    else:
        checks.append(_check("workflow YAML syntax", "skipped", "No workflow YAML supplied."))
    checks.append(_check("build", "skipped", "Repository workspace was not supplied."))
    checks.append(_check("tests", "skipped", "Repository workspace was not supplied."))
    checks.append(_check("original failure verification", "skipped", "No isolated replay was performed."))
    return {
        "passed": False,
        "status": "incomplete",
        "checks": checks,
        "details": "Static configuration checks do not verify the fix.",
    }
