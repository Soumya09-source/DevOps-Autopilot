from pathlib import Path
import os
import stat

import pytest
from tools import patch_applier
from tools.repository_inspector import discover_files, inspect_repository
from tools.workspace_manager import isolated_copy, tree_digest
from tools.patch_applier import apply_changes
from tools.security_utils import safe_relative_path

def test_discovery_excludes_sensitive_and_cache_files(tmp_path):
    (tmp_path / "requirements.txt").write_text("requests==2\n")
    (tmp_path / ".env").write_text("API_KEY=supersecret\n")
    (tmp_path / "node_modules").mkdir(); (tmp_path / "node_modules" / "package.json").write_text("{}")
    (tmp_path / "src").mkdir(); (tmp_path / "src" / "app.py").write_text("print('ok')\n")
    found = [p.relative_to(tmp_path).as_posix() for p in discover_files(tmp_path)]
    assert "requirements.txt" in found and "src/app.py" in found
    assert ".env" not in found and all("node_modules" not in p for p in found)

def test_repository_context_redacts_secret(tmp_path):
    (tmp_path / "requirements.txt").write_text("requests==2\n")
    (tmp_path / "src").mkdir(); (tmp_path / "src" / "app.py").write_text("password = hunter2\n")
    context = inspect_repository(tmp_path, "ModuleNotFoundError")
    assert "hunter2" not in context["context"]

def test_isolated_copy_excludes_secrets_and_preserves_tree(tmp_path):
    (tmp_path / "a.txt").write_text("safe")
    (tmp_path / ".env").write_text("secret")
    with isolated_copy(tmp_path) as workspace:
        assert (workspace["path"] / "a.txt").read_text() == "safe"
        assert not (workspace["path"] / ".env").exists()
        assert str((tmp_path / "a.txt").resolve()) in workspace["mapping"]

def test_patch_applies_exact_replacement_in_temp(tmp_path):
    (tmp_path / "requirements.txt").write_text("old==1\n")
    result = apply_changes(tmp_path, [{"path":"requirements.txt", "original":"old==1", "replacement":"new==1"}])
    assert result["applied"] and "new==1" in (tmp_path / "requirements.txt").read_text()
    assert "requirements.txt" in result["diff"]


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        (
            [
                {"path":"file.txt", "original":"first", "replacement":"1st"},
                {"path":"file.txt", "original":"last", "replacement":"final"},
            ],
            "1st middle final",
        ),
        (
            [
                {"path":"file.txt", "original":"first", "replacement":"a much longer first"},
                {"path":"file.txt", "original":"middle", "replacement":"m"},
                {"path":"file.txt", "original":"last", "replacement":"end"},
            ],
            "a much longer first m end",
        ),
    ],
)
def test_patch_consolidates_independent_changes_in_one_file(
    tmp_path, changes, expected
):
    target = tmp_path / "file.txt"
    target.write_text("first middle last")
    target.chmod(0o640)

    result = apply_changes(tmp_path, changes)

    assert result["applied"]
    assert target.read_text() == expected
    assert result["files"] == ["file.txt"]
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


def test_patch_applies_same_file_changes_with_case_normalized_paths(tmp_path):
    target = tmp_path / "file.txt"
    target.write_text("first middle")
    result = apply_changes(
        tmp_path,
        [
            {"path":"FILE.TXT", "original":"first", "replacement":"one"},
            {"path":"file.txt", "original":"middle", "replacement":"two"},
        ],
    )

    assert result["applied"]
    assert target.read_text() == "one two"
    assert result["files"] == ["file.txt"]


@pytest.mark.parametrize(
    ("content", "changes", "error"),
    [
        (
            "alpha beta gamma",
            [
                {"path":"file.txt", "original":"alpha beta", "replacement":"x"},
                {"path":"file.txt", "original":"beta gamma", "replacement":"y"},
            ],
            "overlapping",
        ),
        (
            "same anchor",
            [
                {"path":"file.txt", "original":"same", "replacement":"one"},
                {"path":"file.txt", "original":"same", "replacement":"two"},
            ],
            "Duplicate edit anchor",
        ),
        (
            "aaa",
            [{"path":"file.txt", "original":"aa", "replacement":"x"}],
            "exactly once",
        ),
        (
            "current text",
            [{"path":"file.txt", "original":"missing", "replacement":"new"}],
            "exactly once",
        ),
        (
            "current text",
            [
                {"path":"file.txt", "original":"", "replacement":"prefix"},
                {"path":"file.txt", "original":"current", "replacement":"updated"},
            ],
            "Empty original-text anchors",
        ),
    ],
)
def test_patch_rejects_ambiguous_or_conflicting_same_file_changes(
    tmp_path, content, changes, error
):
    target = tmp_path / "file.txt"
    target.write_text(content)

    result = apply_changes(tmp_path, changes)

    assert not result["applied"]
    assert error in result["error"]
    assert target.read_text() == content
    assert result["files"] == []


def test_patch_validates_all_files_before_writing(tmp_path):
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("first")
    second.write_text("second")

    result = apply_changes(
        tmp_path,
        [
            {"path":"first.txt", "original":"first", "replacement":"updated"},
            {"path":"second.txt", "original":"missing", "replacement":"updated"},
        ],
    )

    assert not result["applied"]
    assert first.read_text() == "first"
    assert second.read_text() == "second"
    assert result["files"] == []


def test_patch_stages_all_files_before_atomic_replacement(tmp_path, monkeypatch):
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("first")
    second.write_text("second")
    original_replace = os.replace
    calls = []

    def inspect_atomic_replace(source, destination, *, src_dir_fd, dst_dir_fd):
        calls.append((source, destination))
        assert source.startswith(".devops-agent-")
        assert source.endswith(".tmp")
        if len(calls) == 1:
            staged = [
                name
                for name in os.listdir(src_dir_fd)
                if name.startswith(".devops-agent-") and name.endswith(".tmp")
            ]
            assert len(staged) == 2
            assert first.read_text() == "first"
            assert second.read_text() == "second"
        return original_replace(
            source,
            destination,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
        )

    monkeypatch.setattr(patch_applier.os, "replace", inspect_atomic_replace)

    result = apply_changes(
        tmp_path,
        [
            {"path":"first.txt", "original":"first", "replacement":"updated first"},
            {"path":"second.txt", "original":"second", "replacement":"updated second"},
        ],
    )

    assert result["applied"]
    assert len(calls) == 2
    assert first.read_text() == "updated first"
    assert second.read_text() == "updated second"
    assert not list(tmp_path.glob(".devops-agent-*.tmp"))


def test_patch_rolls_back_after_second_atomic_replacement_fails(
    tmp_path, monkeypatch
):
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("first")
    second.write_text("second")
    original_replace = os.replace
    calls = []

    def fail_second_replace(source, destination, *, src_dir_fd, dst_dir_fd):
        calls.append((source, destination))
        if len(calls) == 2:
            raise OSError("simulated replacement failure")
        return original_replace(
            source,
            destination,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
        )

    monkeypatch.setattr(patch_applier.os, "replace", fail_second_replace)

    result = apply_changes(
        tmp_path,
        [
            {"path":"first.txt", "original":"first", "replacement":"updated first"},
            {"path":"second.txt", "original":"second", "replacement":"updated second"},
        ],
    )

    assert not result["applied"]
    assert "Could not stage or replace patch files (OSError)." in result["error"]
    assert first.read_text() == "first"
    assert second.read_text() == "second"
    assert len(calls) == 3
    assert not list(tmp_path.glob(".devops-agent-*.tmp"))


def test_patch_reports_rollback_failure_without_suppressing_it(tmp_path, monkeypatch):
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("first")
    second.write_text("second")
    original_replace = os.replace
    calls = []

    def fail_second_then_first_rollback(
        source, destination, *, src_dir_fd, dst_dir_fd
    ):
        calls.append((source, destination))
        if len(calls) == 2:
            raise OSError("simulated replacement failure")
        if len(calls) == 3:
            raise PermissionError("simulated rollback failure")
        return original_replace(
            source,
            destination,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
        )

    monkeypatch.setattr(
        patch_applier.os, "replace", fail_second_then_first_rollback
    )

    result = apply_changes(
        tmp_path,
        [
            {"path":"first.txt", "original":"first", "replacement":"updated first"},
            {"path":"second.txt", "original":"second", "replacement":"updated second"},
        ],
    )

    assert not result["applied"]
    assert "Rollback failed for first.txt (PermissionError)." in result["error"]
    assert str(tmp_path) not in result["error"]
    assert first.read_text() == "updated first"
    assert second.read_text() == "second"
    assert not list(tmp_path.glob(".devops-agent-*.tmp"))


def test_patch_rejects_symlink_targets_without_modifying_external_file(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    external = tmp_path / "external.txt"
    external.write_text("outside")
    (repo / "link.txt").symlink_to(external)

    result = apply_changes(
        repo,
        [{"path":"link.txt", "original":"outside", "replacement":"changed"}],
    )

    assert not result["applied"]
    assert external.read_text() == "outside"
    assert not list(repo.glob(".devops-agent-*.tmp"))


def test_nested_symlink_swap_during_replace_does_not_write_outside_workspace(
    tmp_path, monkeypatch
):
    repo = tmp_path / "repo"
    nested = repo / "nested"
    nested.mkdir(parents=True)
    target = nested / "file.txt"
    target.write_text("original")
    external = tmp_path / "external"
    external.mkdir()
    external_file = external / "file.txt"
    external_file.write_text("outside")
    original_replace = os.replace
    swapped = False

    def swap_parent_then_replace(source, destination, *, src_dir_fd, dst_dir_fd):
        nonlocal swapped
        if not swapped:
            nested.rename(repo / "renamed")
            nested.symlink_to(external, target_is_directory=True)
            swapped = True
        return original_replace(
            source,
            destination,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
        )

    monkeypatch.setattr(patch_applier.os, "replace", swap_parent_then_replace)

    result = apply_changes(
        repo,
        [{"path":"nested/file.txt", "original":"original", "replacement":"changed"}],
    )

    assert not result["applied"]
    assert external_file.read_text() == "outside"
    assert (repo / "renamed" / "file.txt").read_text() == "original"
    assert (repo / "nested").is_symlink()
    assert not list(repo.rglob(".devops-agent-*.tmp"))


@pytest.mark.parametrize("bad", ["../outside.txt", "C:/outside.txt", ".env", "node_modules/pwn.js", "id_rsa"])
def test_patch_rejects_traversal_and_sensitive_paths(bad):
    with pytest.raises(ValueError): safe_relative_path(bad)

def test_patch_rejects_stale_original(tmp_path):
    (tmp_path / "file.txt").write_text("current")
    result = apply_changes(tmp_path, [{"path":"file.txt", "original":"stale", "replacement":"new"}])
    assert not result["applied"]
    assert (tmp_path / "file.txt").read_text() == "current"

def test_tree_digest_detects_file_changes(tmp_path):
    path = tmp_path / "file.txt"; path.write_text("one")
    first = tree_digest(tmp_path); path.write_text("two")
    assert first != tree_digest(tmp_path)
