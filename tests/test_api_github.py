import subprocess

import pytest

from api import github


def test_normalize_accepts_only_repository_root_https_urls():
    assert github.normalize_public_github_url("https://github.com/OpenAI/example") == "https://github.com/OpenAI/example.git"
    assert github.normalize_public_github_url("https://github.com/OpenAI/example.git") == "https://github.com/OpenAI/example.git"


@pytest.mark.parametrize("url", [
    "http://github.com/owner/repo",
    "https://evil.example/owner/repo",
    "https://user:password@github.com/owner/repo",
    "git@github.com:owner/repo.git",
    "https://github.com/owner/repo/tree/main",
    "https://github.com/../repo",
])
def test_normalize_rejects_noncanonical_or_unsafe_urls(url):
    with pytest.raises(ValueError):
        github.normalize_public_github_url(url)


def test_clone_is_shallow_and_disables_submodules_and_git_prompts(tmp_path, monkeypatch):
    monkeypatch.setattr(github, "CLONE_ROOT", tmp_path / "managed")
    observed = {}

    def fake_run(command, **kwargs):
        observed["command"] = command
        observed["environment"] = kwargs["env"]
        destination = tmp_path / "managed" / command[-1].split("\\")[-1]
        destination.mkdir(parents=True)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(github.subprocess, "run", fake_run)
    path, remote = github.clone_public_github_repository("https://github.com/owner/repo")

    assert path.is_dir()
    assert remote == "https://github.com/owner/repo.git"
    assert "--depth" in observed["command"] and "--no-recurse-submodules" in observed["command"]
    assert observed["environment"]["GIT_TERMINAL_PROMPT"] == "0"
