"""Narrow public GitHub repository cloning for API investigations."""
import os
import re
import subprocess
import uuid
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CLONE_ROOT = PROJECT_ROOT / "storage" / "github_repositories"
_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")


def normalize_public_github_url(value: str) -> str:
    """Accept only canonical HTTPS URLs to a repository root on github.com."""
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Enter a valid GitHub HTTPS repository URL.") from exc
    if (parsed.scheme.lower() != "https" or parsed.hostname != "github.com" or
            parsed.username or parsed.password or port not in (None, 443) or
            parsed.query or parsed.fragment):
        raise ValueError("Only public https://github.com/owner/repository URLs are supported.")
    parts = parsed.path.strip("/").split("/")
    if len(parts) != 2:
        raise ValueError("Use the repository root URL, such as https://github.com/owner/repository.")
    owner, repository = parts
    if repository.lower().endswith(".git"):
        repository = repository[:-4]
    if (not owner or not repository or owner in {".", ".."} or repository in {".", ".."} or
            not _SEGMENT.fullmatch(owner) or not _SEGMENT.fullmatch(repository)):
        raise ValueError("The GitHub owner or repository name is invalid.")
    return f"https://github.com/{owner}/{repository}.git"


def clone_public_github_repository(value: str, timeout: int = 180) -> tuple[Path, str]:
    """Shallow-clone a public repo to a managed directory; never push or recurse submodules."""
    remote = normalize_public_github_url(value)
    CLONE_ROOT.mkdir(parents=True, exist_ok=True)
    destination = (CLONE_ROOT / uuid.uuid4().hex).resolve()
    if CLONE_ROOT.resolve() not in destination.parents:
        raise RuntimeError("Managed clone destination failed its path check.")
    environment = os.environ.copy()
    environment.update({
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_ALLOW_PROTOCOL": "https",
    })
    try:
        result = subprocess.run(
            ["git", "clone", "--depth", "1", "--single-branch", "--no-tags", "--no-recurse-submodules", "--", remote, str(destination)],
            capture_output=True, text=True, timeout=timeout, check=False, env=environment,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("Git is not installed or is not available on the API server PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        _remove_clone(destination)
        raise RuntimeError(f"GitHub clone timed out after {timeout} seconds.") from exc
    if result.returncode != 0:
        _remove_clone(destination)
        details = (result.stderr or result.stdout or "Git clone failed.")[-1200:]
        if any(marker in details.lower() for marker in ("terminal prompts disabled", "could not read username", "repository not found", "authentication failed")):
            raise RuntimeError("GitHub could not access that repository. Confirm the URL and that it is public; private repositories are not supported.")
        raise RuntimeError(details.strip())
    if not destination.is_dir():
        raise RuntimeError("Git reported success but did not create the managed clone directory.")
    return destination, remote


def _remove_clone(path: Path) -> None:
    resolved = path.resolve()
    root = CLONE_ROOT.resolve()
    if root in resolved.parents:
        import shutil
        shutil.rmtree(resolved, ignore_errors=True)


def remove_managed_clone(path: Path) -> None:
    """Remove only a path created below the managed clone root."""
    _remove_clone(path)
