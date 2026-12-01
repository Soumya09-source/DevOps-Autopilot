from types import SimpleNamespace
from tools import git_manager
from tools.patch_applier import apply_changes

def test_repository_change_before_approval_blocks_branch(monkeypatch, tmp_path):
    original = {"is_git":True, "digest":"old", "head":"abc", "branch":"main", "clean":True}
    changed = {**original, "digest":"new"}
    monkeypatch.setattr(git_manager, "repository_state", lambda root: changed)
    called = []
    monkeypatch.setattr(git_manager, "_git", lambda *a: (called.append(a) or SimpleNamespace(returncode=0, stdout="", stderr="")))
    result = git_manager.apply_approved(tmp_path, original, [], "")
    assert not result["applied"]
    assert "changed after validation" in result["error"]
    assert called == []

def test_approved_patch_creates_branch_and_reports_rollback(monkeypatch, tmp_path):
    (tmp_path / "file.txt").write_text("old\n")
    state = {"is_git":True, "digest":"same", "head":"abc", "branch":"main", "clean":True}
    monkeypatch.setattr(git_manager, "repository_state", lambda root: state)
    def fake_git(root, *args):
        if args[:1] == ("switch",) and "-c" in args:
            state["branch"] = "devops-agent/fix-ci-failure"
        return SimpleNamespace(returncode=1 if args[0] == "show-ref" else 0, stdout="", stderr="")
    monkeypatch.setattr(git_manager, "_git", fake_git)
    changes = [{"path":"file.txt", "original":"old", "replacement":"new"}]
    temp = tmp_path / "candidate"; temp.mkdir(); (temp / "file.txt").write_text("old\n")
    expected_diff = apply_changes(temp, changes)["diff"]
    result = git_manager.apply_approved(tmp_path, state, changes, expected_diff)
    assert result["applied"] and result["branch"] == "devops-agent/fix-ci-failure"
    assert (tmp_path / "file.txt").read_text() == "new\n"
    assert "git restore" in result["rollback"]


def test_unrelated_dirty_changes_block_branch_creation_without_altering_worktree(monkeypatch, tmp_path):
    (tmp_path / "file.txt").write_text("old\n")
    (tmp_path / "other.txt").write_text("work in progress\n")
    state = {"is_git":True, "digest":"same", "head":"abc", "branch":"main", "clean":False}
    monkeypatch.setattr(git_manager, "repository_state", lambda root: state)
    def fake_git(root, *args):
        if args[:1] == ("switch",) and "-c" in args:
            state["branch"] = "devops-agent/fix-ci-failure"
        return SimpleNamespace(returncode=1 if args[0] == "show-ref" else 0, stdout="", stderr="")
    monkeypatch.setattr(git_manager, "_git", fake_git)
    changes = [{"path":"file.txt", "original":"old", "replacement":"new"}]
    temp = tmp_path / "candidate"; temp.mkdir()
    (temp / "file.txt").write_text("old\n")
    expected_diff = apply_changes(temp, changes)["diff"]

    result = git_manager.apply_approved(tmp_path, state, changes, expected_diff)

    assert not result["applied"]
    assert "uncommitted changes" in result["error"]
    assert state["branch"] == "main"
    assert (tmp_path / "file.txt").read_text() == "old\n"
    assert (tmp_path / "other.txt").read_text() == "work in progress\n"


def test_dirty_worktree_is_not_switched_to_a_remediation_branch(monkeypatch, tmp_path):
    (tmp_path / "file.txt").write_text("old\n")
    (tmp_path / "other.txt").write_text("work in progress\n")
    state = {"is_git":True, "digest":"same", "head":"abc", "branch":"main", "clean":False}
    candidate = tmp_path / "candidate"; candidate.mkdir()
    (candidate / "file.txt").write_text("old\n")
    expected_diff = apply_changes(candidate, [{"path":"file.txt", "original":"old", "replacement":"new"}])["diff"]
    def fake_git(root, *args):
        if args[:1] == ("show-ref",):
            return SimpleNamespace(returncode=1, stdout="", stderr="")
        if args[:1] == ("switch",):
            state["branch"] = "devops-agent/fix-ci-failure"
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(git_manager, "repository_state", lambda root: state)
    monkeypatch.setattr(git_manager, "_git", fake_git)
    monkeypatch.setattr(git_manager, "_patch_targets_dirty", lambda root, changes: [])
    result = git_manager.apply_approved(
        tmp_path,
        state,
        [{"path":"file.txt", "original":"old", "replacement":"new"}],
        expected_diff,
    )
    assert not result["applied"]
    assert "uncommitted changes" in result["error"]
    assert state["branch"] == "main"
    assert (tmp_path / "file.txt").read_text() == "old\n"
    assert (tmp_path / "other.txt").read_text() == "work in progress\n"


def test_dirty_patch_target_is_blocked(monkeypatch, tmp_path):
    (tmp_path / "file.txt").write_text("user edit\n")
    state = {"is_git":True, "digest":"same", "head":"abc", "branch":"main", "clean":True}
    monkeypatch.setattr(git_manager, "repository_state", lambda root: state)
    monkeypatch.setattr(git_manager, "_patch_targets_dirty", lambda root, changes: [" M file.txt"])

    result = git_manager.apply_approved(
        tmp_path,
        state,
        [{"path":"file.txt", "original":"old", "replacement":"new"}],
        "approved diff",
    )

    assert not result["applied"]
    assert "patch-target" in result["error"]
    assert (tmp_path / "file.txt").read_text() == "user edit\n"


def test_branch_creation_failure_preserves_repository_contents(monkeypatch, tmp_path):
    (tmp_path / "file.txt").write_text("old\n")
    (tmp_path / "other.txt").write_text("work in progress\n")
    state = {"is_git":True, "digest":"same", "head":"abc", "branch":"main", "clean":True}
    monkeypatch.setattr(git_manager, "repository_state", lambda root: state)
    monkeypatch.setattr(git_manager, "_patch_targets_dirty", lambda root, changes: [])
    def fake_git(root, *args):
        if args[:1] == ("switch",):
            return SimpleNamespace(returncode=1, stdout="", stderr="branch switch failed")
        return SimpleNamespace(returncode=1, stdout="", stderr="")
    monkeypatch.setattr(git_manager, "_git", fake_git)

    result = git_manager.apply_approved(
        tmp_path,
        state,
        [{"path":"file.txt", "original":"old", "replacement":"new"}],
        "approved diff",
    )

    assert not result["applied"]
    assert "branch switch failed" in result["error"]
    assert (tmp_path / "file.txt").read_text() == "old\n"
    assert (tmp_path / "other.txt").read_text() == "work in progress\n"


def test_patch_application_failure_returns_to_original_branch(monkeypatch, tmp_path):
    (tmp_path / "file.txt").write_text("old\n")
    (tmp_path / "other.txt").write_text("work in progress\n")
    state = {"is_git":True, "digest":"same", "head":"abc", "branch":"main", "clean":True}
    expected_state = dict(state)
    monkeypatch.setattr(git_manager, "repository_state", lambda root: state)
    monkeypatch.setattr(git_manager, "_patch_targets_dirty", lambda root, changes: [])
    calls = []
    def fake_git(root, *args):
        calls.append(args)
        if args[:1] == ("show-ref",):
            return SimpleNamespace(returncode=1, stdout="", stderr="")
        if args[:1] == ("switch",):
            state["branch"] = "devops-agent/fix-ci-failure" if "-c" in args else "main"
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[:1] == ("restore",):
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[:1] == ("branch",):
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(git_manager, "_git", fake_git)
    monkeypatch.setattr(git_manager, "apply_changes", lambda root, changes: {"applied":False, "diff":"","files":["file.txt"], "error":"write failed"})

    result = git_manager.apply_approved(
        tmp_path,
        expected_state,
        [{"path":"file.txt", "original":"old", "replacement":"new"}],
        "approved diff",
    )

    assert not result["applied"]
    assert ("switch", "main") in calls
    assert (tmp_path / "file.txt").read_text() == "old\n"
    assert (tmp_path / "other.txt").read_text() == "work in progress\n"
