"""Approval-time optimistic checks and branch application; never commits or pushes."""
import subprocess
from pathlib import Path
from tools.workspace_manager import tree_digest
from tools.patch_applier import apply_changes

def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=30)

def repository_state(root):
    root = Path(root).resolve()
    inside = _git(root, "rev-parse", "--show-toplevel")
    if inside.returncode: return {"is_git": False, "digest": tree_digest(root), "clean": False, "reason": "Not a Git repository; automatic approval application is unavailable."}
    status = _git(root, "status", "--porcelain")
    head = _git(root, "rev-parse", "HEAD")
    branch = _git(root, "branch", "--show-current")
    return {"is_git": True, "root": inside.stdout.strip(), "digest": tree_digest(root), "head": head.stdout.strip(), "branch": branch.stdout.strip(),
            "clean": status.returncode == 0 and not status.stdout.strip(), "status": status.stdout}

def _patch_targets_dirty(root, changes):
    paths = []
    for change in changes:
        path = change.get("path")
        if isinstance(path, str) and path:
            paths.append(path)
    if not paths:
        return []
    status = _git(root, "status", "--porcelain", "--untracked-files=all", "--", *paths)
    if status.returncode:
        return ["Could not verify patch-target worktree changes."]
    return [line for line in status.stdout.splitlines() if line.strip()]

def apply_approved(root, expected_state, changes, expected_diff):
    root = Path(root).resolve()
    current = repository_state(root)
    if (current.get("digest") != expected_state.get("digest") or current.get("head") != expected_state.get("head")
            or current.get("branch") != expected_state.get("branch")):
        return {"applied": False, "error": "Repository changed after validation. Re-run investigation and validation before applying."}
    if not current.get("is_git"):
        return {"applied": False, "error": "Applying requires a Git repository."}
    target_status = _patch_targets_dirty(root, changes)
    if target_status:
        return {"applied": False, "error": "A patch-target file has unrelated uncommitted changes. Re-run investigation and approval after those changes are accounted for."}
    if not current.get("clean"):
        return {
            "applied": False,
            "error": "The repository has unrelated uncommitted changes. Commit or stash them before applying so they are not carried onto the remediation branch.",
        }
    base = "devops-agent/fix-ci-failure"
    branch = base
    suffix = 1
    while _git(root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0:
        suffix += 1; branch = f"{base}-{suffix}"
    created = _git(root, "switch", "-c", branch)
    if created.returncode: return {"applied": False, "error": created.stderr}
    before_write = repository_state(root)
    if (before_write.get("digest") != expected_state.get("digest") or before_write.get("head") != expected_state.get("head")
            or before_write.get("branch") != branch):
        return {"applied": False, "branch": branch, "error": "Repository changed while creating the fix branch. No patch was applied; revalidate before continuing."}
    result = apply_changes(root, changes)
    if not result["applied"] or result["diff"] != expected_diff:
        if result["applied"]:
            tracked, untracked = [], []
            for filename in result["files"]:
                check = _git(root, "ls-files", "--error-unmatch", "--", filename)
                (tracked if check.returncode == 0 else untracked).append(filename)
            if tracked:
                restored = _git(root, "restore", f"--source={expected_state['head']}", "--staged", "--worktree", "--", *tracked)
                if restored.returncode: return {"applied": False, "branch": branch, "error": "Diff mismatch; safe restoration failed. The fix branch was kept for manual review."}
            if untracked:
                cleaned = _git(root, "clean", "-f", "--", *untracked)
                if cleaned.returncode: return {"applied": False, "branch": branch, "error": "Diff mismatch; safe cleanup failed. The fix branch was kept for manual review."}
        restore_branch = _git(root, "switch", expected_state["branch"])
        if restore_branch.returncode:
            return {"applied": False, "branch": branch, "error": "Patch verification failed and Git could not return to the original branch. Inspect the branch and working tree before proceeding."}
        _git(root, "branch", "-D", branch)
        return {"applied": False, "error": result.get("error") or "Applied diff differed from the approved validated diff; branch discarded."}
    return {"applied": True, "branch": branch, "files": result["files"], "diff": result["diff"],
            "rollback": (f"Review the uncommitted change with git diff -- {', '.join(result['files'])}. "
                         f"If those files have no later edits, restore tracked files from {expected_state['branch']} with git restore --source={expected_state['branch']} --worktree -- <file>. "
                         f"Remove any newly added files after reviewing them, then run git switch {expected_state['branch']} and git branch -D {branch}.")}
