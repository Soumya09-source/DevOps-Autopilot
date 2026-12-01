import subprocess
from types import SimpleNamespace

from tools.validation_tools import (
    DEFAULT_PYTHON_VALIDATION_IMAGE,
    _PYTEST_PROBE_COMMAND,
    _auto_pull_enabled,
    _container,
    _docker_available,
    _ensure_image,
    validate,
    validate_workspace,
)


def test_invalid_yaml_fails():
    result = validate({}, "jobs: [\n  broken: yes\n   bad: no")
    assert result["passed"] is False


def test_valid_yaml_parses():
    result = validate({}, "name: test\njobs:\n  test:\n    steps: []\n")
    assert result["passed"] is False
    assert result["status"] == "incomplete"
    assert any(check["name"] == "workflow YAML syntax" and check["passed"] for check in result["checks"])


def test_config_files_are_checked_without_claiming_full_resolution(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text('{"ok": true}')
    (tmp_path / "pyproject.toml").write_text("[tool.demo]\nvalue = 1\n")
    (tmp_path / "setup.cfg").write_text("[metadata]\nname = demo\n")
    (tmp_path / "app.py").write_text("print('checked in Docker')\n")
    monkeypatch.setattr("tools.validation_tools._docker_available", lambda image: (False, "Docker unavailable"))
    report = validate_workspace(tmp_path, {"category": "build error"})
    assert any(c["name"].startswith("configuration:") and c["passed"] for c in report["checks"])
    assert report["passed"] is False
    assert report["status"] == "unavailable"
    assert not any(c["passed"] for c in report["checks"] if c["name"] == "Python syntax")


def test_python_validation_uses_dedicated_default_image(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("print('checked in Docker')\n")
    monkeypatch.delenv("DEVOPS_AGENT_PYTHON_IMAGE", raising=False)
    docker_images = []
    container_images = []

    def docker_available(image):
        docker_images.append(image)
        return True, "Docker daemon is available."

    def image_available(image):
        docker_images.append(image)
        return True, "Python validation image is available."

    def run_container(workspace, image, command, timeout=180):
        container_images.append(image)
        return {
            "status": "passed",
            "exit_code": 0,
            "stdout": "",
            "stderr": "",
            "details": "",
        }

    monkeypatch.setattr("tools.validation_tools._docker_available", docker_available)
    monkeypatch.setattr("tools.validation_tools._ensure_image", image_available)
    monkeypatch.setattr("tools.validation_tools._container", run_container)

    validate_workspace(tmp_path, {"category": "build error", "build_subtype": "syntax"})

    assert DEFAULT_PYTHON_VALIDATION_IMAGE == "devops-agent-python-validation:3.12-pytest-8.3.5"
    assert docker_images == [DEFAULT_PYTHON_VALIDATION_IMAGE] * 2
    assert container_images
    assert set(container_images) == {DEFAULT_PYTHON_VALIDATION_IMAGE}


def test_python_validation_uses_explicit_image_override(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("print('checked in Docker')\n")
    configured_image = "validation-images/python:local-test"
    monkeypatch.setenv("DEVOPS_AGENT_PYTHON_IMAGE", configured_image)
    selected_images = []

    def selected_image(image):
        selected_images.append(image)
        return True, "Python validation image is available."

    def run_container(workspace, image, command, timeout=180):
        selected_images.append(image)
        return {
            "status": "passed",
            "exit_code": 0,
            "stdout": "",
            "stderr": "",
            "details": "",
        }

    monkeypatch.setattr("tools.validation_tools._docker_available", selected_image)
    monkeypatch.setattr("tools.validation_tools._ensure_image", selected_image)
    monkeypatch.setattr("tools.validation_tools._container", run_container)

    validate_workspace(tmp_path, {"category": "build error", "build_subtype": "syntax"})

    assert selected_images
    assert set(selected_images) == {configured_image}


def test_docker_daemon_must_be_running(monkeypatch):
    monkeypatch.setattr("tools.validation_tools.shutil.which", lambda _: "/usr/local/bin/docker")
    monkeypatch.setattr(
        "tools.validation_tools.subprocess.run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1, "", "daemon is stopped"),
    )
    available, detail = _docker_available()
    assert not available
    assert "Docker unavailable" in detail
    assert "daemon is stopped" in detail


def test_docker_daemon_platform_normalizes_apple_silicon(monkeypatch):
    monkeypatch.setattr("tools.validation_tools.shutil.which", lambda _: "/usr/local/bin/docker")
    monkeypatch.setattr(
        "tools.validation_tools.subprocess.run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, "linux/aarch64\n", ""),
    )
    available, detail = _docker_available()
    assert available
    assert "linux/arm64" in detail


def test_missing_docker_cli_is_reported(monkeypatch):
    monkeypatch.setattr("tools.validation_tools.shutil.which", lambda _: None)
    available, detail = _docker_available()
    assert not available
    assert "CLI is not installed" in detail


def test_missing_image_is_not_pulled_by_default(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[1:3] == ["info", "--format"]:
            return subprocess.CompletedProcess(command, 0, "linux/arm64", "")
        return subprocess.CompletedProcess(command, 1, "", "not found")

    monkeypatch.setattr(
        "tools.validation_tools.subprocess.run",
        run,
    )
    monkeypatch.setenv("DEVOPS_AGENT_AUTO_PULL_IMAGES", "false")
    available, detail = _ensure_image(DEFAULT_PYTHON_VALIDATION_IMAGE)
    assert not available
    assert "automatic image pulls are disabled" in detail
    assert len(calls) == 2
    assert calls[1][:3] == ["docker", "image", "inspect"]
    assert calls[1][-1] == DEFAULT_PYTHON_VALIDATION_IMAGE


def test_local_image_platform_matches_daemon(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        output = "linux/aarch64" if command[1:3] == ["info", "--format"] else "linux/arm64"
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr("tools.validation_tools.subprocess.run", run)
    available, detail = _ensure_image("python:3.12-slim")
    assert available
    assert "available locally for linux/arm64" in detail
    assert len(calls) == 2
    assert all(command[1] != "pull" for command in calls)


def test_auto_pull_uses_loaded_configuration_when_environment_is_unset(monkeypatch):
    monkeypatch.delenv("DEVOPS_AGENT_AUTO_PULL_IMAGES", raising=False)
    monkeypatch.setattr(
        "tools.validation_tools.settings",
        SimpleNamespace(auto_pull_images=True),
    )
    assert _auto_pull_enabled()


def test_missing_image_is_pulled_when_enabled(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[1:3] == ["info", "--format"]:
            return subprocess.CompletedProcess(command, 0, "linux/aarch64", "")
        if command[1:3] == ["image", "inspect"] and len(calls) in (2, 4):
            output = "linux/arm64" if len(calls) == 4 else ""
            code = 0 if len(calls) == 4 else 1
            return subprocess.CompletedProcess(command, code, output, "not found" if code else "")
        if command[1] == "pull":
            return subprocess.CompletedProcess(command, 0, "Downloaded", "")
        if command[1:3] == ["image", "inspect"]:
            return subprocess.CompletedProcess(command, 1, "", "not found")
        raise AssertionError(f"Unexpected Docker command: {command}")

    monkeypatch.setattr("tools.validation_tools.subprocess.run", run)
    monkeypatch.setenv("DEVOPS_AGENT_AUTO_PULL_IMAGES", "true")
    available, detail = _ensure_image("python:3.12-slim")
    assert available
    assert "pulled and verified for linux/arm64" in detail
    assert calls[2] == ["docker", "pull", "--platform", "linux/arm64", "python:3.12-slim"]


def test_image_pull_failure_is_reported(monkeypatch):
    def run(command, **kwargs):
        if command[1:3] == ["info", "--format"]:
            return subprocess.CompletedProcess(command, 0, "linux/arm64", "")
        code = 17 if command[1] == "pull" else 1
        return subprocess.CompletedProcess(command, code, "", "registry denied")

    monkeypatch.setattr("tools.validation_tools.subprocess.run", run)
    available, detail = _ensure_image("python:3.12-slim", auto_pull=True)
    assert not available
    assert "pull failed (exit code 17)" in detail
    assert "registry denied" in detail


def test_wrong_architecture_image_requires_native_pull(monkeypatch):
    calls = []
    pulled = False

    def run(command, **kwargs):
        nonlocal pulled
        calls.append(command)
        if command[1:3] == ["info", "--format"]:
            return subprocess.CompletedProcess(command, 0, "linux/arm64", "")
        if command[1:3] == ["image", "inspect"]:
            return subprocess.CompletedProcess(
                command, 0, "linux/arm64" if pulled else "linux/amd64", ""
            )
        if command[1] == "pull":
            pulled = True
            return subprocess.CompletedProcess(command, 0, "Downloaded", "")
        return subprocess.CompletedProcess(command, 0, "Downloaded", "")

    monkeypatch.setattr("tools.validation_tools.subprocess.run", run)
    available, detail = _ensure_image("python:3.12-slim", auto_pull=False)
    assert not available
    assert "daemon requires linux/arm64" in detail
    available, detail = _ensure_image("python:3.12-slim", auto_pull=True)
    assert available
    assert "linux/arm64" in detail
    assert ["docker", "pull", "--platform", "linux/arm64", "python:3.12-slim"] in calls


def test_unavailable_validation_cannot_report_success(tmp_path, monkeypatch):
    (tmp_path / "test_demo.py").write_text("def test_ok():\n    assert True\n")
    monkeypatch.setattr(
        "tools.validation_tools._container",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Container checks must not run when Docker is unavailable")
        ),
    )
    monkeypatch.setattr("tools.validation_tools._docker_available", lambda image: (False, "Docker unavailable"))
    report = validate_workspace(tmp_path, {"category": "test failure"})
    assert report["status"] == "unavailable"
    assert report["passed"] is False
    assert next(c for c in report["checks"] if c["name"] == "tests")["status"] == "unavailable"
    assert next(c for c in report["checks"] if c["name"] == "pytest availability")["status"] == "unavailable"


def test_missing_image_prevents_validation_success(tmp_path, monkeypatch):
    (tmp_path / "test_demo.py").write_text("def test_ok():\n    assert True\n")
    monkeypatch.delenv("DEVOPS_AGENT_PYTHON_IMAGE", raising=False)
    selected_images = []

    def image_missing(image):
        selected_images.append(image)
        return False, "image missing"

    def docker_ready(image):
        selected_images.append(image)
        return True, "ready"

    monkeypatch.setattr("tools.validation_tools._docker_available", docker_ready)
    monkeypatch.setattr("tools.validation_tools._ensure_image", image_missing)
    monkeypatch.setattr(
        "tools.validation_tools._container",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Container checks must not run when the selected image is missing")
        ),
    )
    report = validate_workspace(tmp_path, {"category": "test failure"})
    assert selected_images == [DEFAULT_PYTHON_VALIDATION_IMAGE] * 2
    assert report["status"] == "unavailable"
    assert report["passed"] is False
    assert next(c for c in report["checks"] if c["name"] == "Docker image")["status"] == "unavailable"


def test_container_captures_output_and_mounts_readonly_workspace(tmp_path, monkeypatch):
    (tmp_path / "calculator.py").write_text("def add(a, b): return a + b\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_calculator.py").write_text(
        "from calculator import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"
    )
    captured = {}

    def run(command, **kwargs):
        captured["command"] = command
        return subprocess.CompletedProcess(command, 0, "actual stdout", "actual stderr")

    monkeypatch.setattr("tools.validation_tools.subprocess.run", run)
    result = _container(
        tmp_path,
        DEFAULT_PYTHON_VALIDATION_IMAGE,
        ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
    )
    command = captured["command"]
    assert result["status"] == "passed"
    assert result["exit_code"] == 0
    assert result["stdout"] == "actual stdout"
    assert result["stderr"] == "actual stderr"
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--read-only")] == "--read-only"
    assert command[command.index("--cap-drop") + 1] == "ALL"
    assert command[command.index("--security-opt") + 1] == "no-new-privileges"
    assert command[command.index("--user") + 1].split(":")[0] != "0"
    mounts = [command[i + 1] for i, value in enumerate(command[:-1]) if value == "--mount"]
    assert len(mounts) == 2
    workspace_mount = next(mount for mount in mounts if "target=/workspace" in mount)
    dependency_mount = next(
        mount for mount in mounts if "target=/validation-dependencies" in mount
    )
    assert workspace_mount == f"type=bind,source={tmp_path.resolve()},target=/workspace,readonly"
    assert dependency_mount.endswith("target=/validation-dependencies")
    assert command[command.index("--env") + 1] == "HOME=/tmp"
    environment = [
        command[index + 1]
        for index, value in enumerate(command[:-1])
        if value == "--env"
    ]
    assert "PYTHONPATH=/workspace" in environment
    assert "PYTHONUSERBASE=/validation-dependencies" in environment
    assert "PYTHONPYCACHEPREFIX=/tmp/pycache" in environment
    assert command[-7:] == [
        DEFAULT_PYTHON_VALIDATION_IMAGE,
        "python",
        "-m",
        "pytest",
    ] + ["-q", "-p", "no:cacheprovider"]
    assert not any(argument.startswith("/Users/") for argument in command)
    assert "--privileged" not in command


def test_container_timeout_explicitly_removes_container(tmp_path, monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[1] == "run":
            cidfile = command[command.index("--cidfile") + 1]
            with open(cidfile, "w", encoding="utf-8") as file:
                file.write("container-123")
            raise subprocess.TimeoutExpired(command, timeout=1, output=b"partial out", stderr=b"partial err")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("tools.validation_tools.subprocess.run", run)
    result = _container(tmp_path, "python:3.12-slim", ["python", "-m", "pytest"], timeout=1)
    assert result["status"] == "failed"
    assert result["exit_code"] == 124
    assert result["stdout"] == "partial out"
    assert result["stderr"] == "partial err"
    assert calls[1] == ["docker", "rm", "--force", "container-123"]


def test_successful_test_validation_requires_container_and_original_failure_check(tmp_path, monkeypatch):
    (tmp_path / "test_demo.py").write_text("def test_ok():\n    assert True\n")
    monkeypatch.setattr("tools.validation_tools._docker_available", lambda image: (True, "ready"))
    monkeypatch.setattr("tools.validation_tools._ensure_image", lambda image: (True, "image available"))
    commands = []

    def run(workspace, image, command, timeout=180):
        commands.append(command)
        if command == _PYTEST_PROBE_COMMAND:
            return {
                "status": "passed",
                "exit_code": 0,
                "stdout": "pytest_available\n",
                "stderr": "",
                "details": "",
            }
        return {
            "status": "passed",
            "exit_code": 0,
            "stdout": "2 passed",
            "stderr": "",
            "details": "",
        }

    monkeypatch.setattr("tools.validation_tools._container", run)
    report = validate_workspace(tmp_path, {"category": "test failure"})
    assert report["passed"] is True
    assert report["status"] == "passed"
    assert commands.count(_PYTEST_PROBE_COMMAND) == 1
    assert commands[-1] == ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    assert next(c for c in report["checks"] if c["name"] == "pytest availability")["status"] == "passed"
    assert next(c for c in report["checks"] if c["name"] == "tests")["stdout"] == "2 passed"
    assert next(c for c in report["checks"] if c["name"] == "original failure verification")["passed"]


def test_missing_pytest_marks_tests_and_failure_verification_unavailable(tmp_path, monkeypatch):
    (tmp_path / "requirements.txt").write_text("# No pytest dependency\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_demo.py").write_text("def test_ok():\n    assert True\n")
    monkeypatch.setattr("tools.validation_tools._docker_available", lambda image: (True, "ready"))
    monkeypatch.setattr("tools.validation_tools._ensure_image", lambda image: (True, "image available"))
    commands = []

    def run(workspace, image, command, timeout=180):
        commands.append(command)
        if command[:3] == ["python", "-m", "pip"]:
            return {
                "status": "passed",
                "exit_code": 0,
                "stdout": "requirements installed",
                "stderr": "",
                "details": "",
            }
        if command[:3] == ["python", "-m", "compileall"]:
            return {
                "status": "passed",
                "exit_code": 0,
                "stdout": "",
                "stderr": "",
                "details": "",
            }
        if command == _PYTEST_PROBE_COMMAND:
            return {
                "status": "failed",
                "exit_code": 1,
                "stdout": "",
                "stderr": "ModuleNotFoundError: No module named 'pytest'",
                "details": "",
            }
        raise AssertionError("pytest must not execute if the probe reports it missing")

    monkeypatch.setattr("tools.validation_tools._container", run)
    report = validate_workspace(tmp_path, {"category": "test failure"})

    pytest_check = next(c for c in report["checks"] if c["name"] == "pytest availability")
    test_check = next(c for c in report["checks"] if c["name"] == "tests")
    failure_check = next(c for c in report["checks"] if c["name"] == "original failure verification")
    assert pytest_check["status"] == "unavailable"
    assert "pytest is missing" in pytest_check["details"]
    assert test_check["status"] == "unavailable"
    assert failure_check["status"] == "unavailable"
    assert report["passed"] is False
    assert report["status"] == "unavailable"
    assert ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"] not in commands


def test_missing_pytest_without_dependency_manifest_is_not_skipped_or_passed(tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_demo.py").write_text("def test_ok():\n    assert True\n")
    monkeypatch.setattr("tools.validation_tools._docker_available", lambda image: (True, "ready"))
    monkeypatch.setattr("tools.validation_tools._ensure_image", lambda image: (True, "image available"))

    def run(workspace, image, command, timeout=180):
        if command == _PYTEST_PROBE_COMMAND:
            return {
                "status": "failed",
                "exit_code": 1,
                "stdout": "",
                "stderr": "ModuleNotFoundError: No module named 'pytest'",
                "details": "",
            }
        if command[:3] == ["python", "-m", "compileall"]:
            return {"status": "passed", "exit_code": 0, "stdout": "", "stderr": "", "details": ""}
        raise AssertionError(f"Unexpected container command: {command}")

    monkeypatch.setattr("tools.validation_tools._container", run)
    report = validate_workspace(tmp_path, {"category": "test failure"})

    dependency_check = next(c for c in report["checks"] if c["name"] == "dependency installation")
    pytest_check = next(c for c in report["checks"] if c["name"] == "pytest availability")
    test_check = next(c for c in report["checks"] if c["name"] == "tests")
    assert dependency_check["status"] == "skipped"
    assert pytest_check["status"] == "unavailable"
    assert "Network installation is disabled" in pytest_check["details"]
    assert test_check["status"] == "unavailable"
    assert report["passed"] is False
    assert report["status"] == "unavailable"


def test_failed_container_validation_retains_exit_code_and_streams(tmp_path, monkeypatch):
    (tmp_path / "test_demo.py").write_text("def test_fails():\n    assert False\n")
    monkeypatch.setattr("tools.validation_tools._docker_available", lambda image: (True, "ready"))
    monkeypatch.setattr("tools.validation_tools._ensure_image", lambda image: (True, "image available"))
    def run(workspace, image, command, timeout=180):
        if command == _PYTEST_PROBE_COMMAND:
            return {
                "status": "passed",
                "exit_code": 0,
                "stdout": "pytest_available\n",
                "stderr": "",
                "details": "",
            }
        if command[:3] == ["python", "-m", "compileall"]:
            return {
                "status": "passed",
                "exit_code": 0,
                "stdout": "",
                "stderr": "",
                "details": "",
            }
        return {
            "status": "failed",
            "exit_code": 1,
            "stdout": "assertion output",
            "stderr": "traceback",
            "details": "",
        }

    monkeypatch.setattr("tools.validation_tools._container", run)
    report = validate_workspace(tmp_path, {"category": "test failure"})
    availability_check = next(c for c in report["checks"] if c["name"] == "pytest availability")
    test_check = next(c for c in report["checks"] if c["name"] == "tests")
    assert report["passed"] is False
    assert report["status"] == "failed"
    assert availability_check["status"] == "passed"
    assert test_check["status"] == "failed"
    assert test_check["exit_code"] == 1
    assert test_check["stdout"] == "assertion output"
    assert test_check["stderr"] == "traceback"
    assert not next(c for c in report["checks"] if c["name"] == "original failure verification")["passed"]


def test_dependency_installation_failure_is_not_reported_as_passed(tmp_path, monkeypatch):
    (tmp_path / "requirements.txt").write_text("missing-package==9\n")
    (tmp_path / "app.py").write_text("print('syntax check')\n")
    monkeypatch.setattr("tools.validation_tools._docker_available", lambda image: (True, "ready"))
    monkeypatch.setattr("tools.validation_tools._ensure_image", lambda image: (True, "image available"))

    def run(workspace, image, command, timeout=180):
        if command[:3] == ["python", "-m", "pip"]:
            assert "--user" in command
            assert "--target" not in command
            return {
                "status": "failed",
                "exit_code": 1,
                "stdout": "",
                "stderr": "package unavailable offline",
                "details": "",
            }
        return {
            "status": "passed",
            "exit_code": 0,
            "stdout": "",
            "stderr": "",
            "details": "",
        }

    monkeypatch.setattr("tools.validation_tools._container", run)
    report = validate_workspace(tmp_path, {"category": "dependency"})
    dependency = next(c for c in report["checks"] if c["name"] == "dependency installation")
    assert report["passed"] is False
    assert report["status"] == "failed"
    assert dependency["status"] == "failed"
    assert dependency["exit_code"] == 1
    assert dependency["stderr"] == "package unavailable offline"
