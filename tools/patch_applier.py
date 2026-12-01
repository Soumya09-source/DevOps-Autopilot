"""Apply validated structured replacements to an isolated workspace."""
import difflib
import errno
import os
from pathlib import Path
import secrets
import stat

from tools.security_utils import safe_relative_path


def _find_occurrences(text: str, snippet: str) -> list[int]:
    positions = []
    offset = 0
    while True:
        position = text.find(snippet, offset)
        if position < 0:
            return positions
        positions.append(position)
        offset = position + 1


def _directory_open_flags() -> int:
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise OSError("Secure directory-relative patching is unavailable.")
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _case_match(parent_fd: int, name: str) -> str | None:
    matches = [
        entry for entry in os.listdir(parent_fd) if entry.casefold() == name.casefold()
    ]
    if len(matches) > 1:
        raise ValueError("Patch path is ambiguous under case-insensitive matching.")
    return matches[0] if matches else None


def _file_signature(file_stat: os.stat_result) -> tuple[int, ...]:
    return (
        file_stat.st_dev,
        file_stat.st_ino,
        file_stat.st_mode,
        file_stat.st_size,
        file_stat.st_mtime_ns,
        file_stat.st_ctime_ns,
    )


def _directory_identity(directory_stat: os.stat_result) -> tuple[int, int]:
    return directory_stat.st_dev, directory_stat.st_ino


def _open_parent_directory(
    root_fd: int,
    parts: tuple[str, ...],
    open_fds: list[int],
    created_dirs: list[tuple[int, str, str]],
) -> tuple[int, tuple[str, ...], tuple[tuple[int, int], ...]]:
    current_fd = root_fd
    actual_parts = []
    identities = [_directory_identity(os.fstat(root_fd))]
    flags = _directory_open_flags()

    for part in parts:
        actual = _case_match(current_fd, part)
        if actual is None:
            actual = part
            try:
                os.mkdir(actual, mode=0o755, dir_fd=current_fd)
            except FileExistsError:
                actual = _case_match(current_fd, part)
                if actual is None:
                    raise
            else:
                cleanup_parent_fd = os.dup(current_fd)
                open_fds.append(cleanup_parent_fd)
                created_dirs.append(
                    (
                        cleanup_parent_fd,
                        actual,
                        Path(*actual_parts, actual).as_posix(),
                    )
                )

        child_fd = os.open(actual, flags, dir_fd=current_fd)
        open_fds.append(child_fd)
        current_fd = child_fd
        actual_parts.append(actual)
        identities.append(_directory_identity(os.fstat(child_fd)))

    return current_fd, tuple(actual_parts), tuple(identities)


def _read_target(
    parent_fd: int, name: str
) -> tuple[bool, str, int | None, tuple[int, ...] | None]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    try:
        file_fd = os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        return False, "", None, None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("Refusing to patch a symlink.") from None
        raise

    try:
        before_stat = os.fstat(file_fd)
        if not stat.S_ISREG(before_stat.st_mode):
            raise ValueError("Patch target is not a regular file.")
        with os.fdopen(file_fd, "rb") as source_file:
            file_fd = -1
            contents = source_file.read()
            after_stat = os.fstat(source_file.fileno())
        before_signature = _file_signature(before_stat)
        if before_signature != _file_signature(after_stat):
            raise ValueError("Patch target changed while being read.")
        return (
            True,
            contents.decode("utf-8"),
            stat.S_IMODE(before_stat.st_mode),
            before_signature,
        )
    finally:
        if file_fd >= 0:
            os.close(file_fd)


def _create_temporary(
    parent_fd: int, content: str, permissions: int | None
) -> tuple[str, tuple[int, int]]:
    encoded = content.encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC

    for _ in range(100):
        name = f".devops-agent-{secrets.token_hex(12)}.tmp"
        try:
            file_fd = os.open(
                name,
                flags,
                mode=0o600 if permissions is not None else 0o666,
                dir_fd=parent_fd,
            )
        except FileExistsError:
            continue

        complete = False
        try:
            remaining = memoryview(encoded)
            while remaining:
                written = os.write(file_fd, remaining)
                if written <= 0:
                    raise OSError("Temporary patch file write made no progress.")
                remaining = remaining[written:]
            if permissions is not None:
                os.fchmod(file_fd, permissions)
            os.fsync(file_fd)
            identity = _directory_identity(os.fstat(file_fd))
            complete = True
            return name, identity
        finally:
            os.close(file_fd)
            if not complete:
                try:
                    os.unlink(name, dir_fd=parent_fd)
                except FileNotFoundError:
                    pass

    raise FileExistsError("Could not allocate a unique temporary patch file.")


def _verify_parent_path(root_fd: int, plan: dict) -> None:
    current_fd = root_fd
    opened = []
    try:
        if (
            _directory_identity(os.fstat(root_fd))
            != plan["parent_identities"][0]
        ):
            raise ValueError("Patch workspace changed during application.")
        for index, part in enumerate(plan["parent_parts"], start=1):
            child_fd = os.open(
                part, _directory_open_flags(), dir_fd=current_fd
            )
            opened.append(child_fd)
            if (
                _directory_identity(os.fstat(child_fd))
                != plan["parent_identities"][index]
            ):
                raise ValueError("Patch parent directory changed during application.")
            current_fd = child_fd
    finally:
        for file_fd in reversed(opened):
            os.close(file_fd)


def _directory_is_beneath(root_fd: int, directory_fd: int) -> bool:
    root_identity = _directory_identity(os.fstat(root_fd))
    current_fd = os.dup(directory_fd)
    try:
        for _ in range(256):
            current_identity = _directory_identity(os.fstat(current_fd))
            if current_identity == root_identity:
                return True
            parent_fd = os.open("..", _directory_open_flags(), dir_fd=current_fd)
            parent_identity = _directory_identity(os.fstat(parent_fd))
            if parent_identity == current_identity:
                os.close(parent_fd)
                return False
            os.close(current_fd)
            current_fd = parent_fd
        return False
    finally:
        os.close(current_fd)


def _verify_target_snapshot(parent_fd: int, plan: dict) -> None:
    try:
        target_stat = os.stat(
            plan["target_name"], dir_fd=parent_fd, follow_symlinks=False
        )
    except FileNotFoundError:
        if plan["existed"]:
            raise ValueError("Patch target disappeared during application.")
        return

    if not plan["existed"] or _file_signature(target_stat) != plan["signature"]:
        raise ValueError("Patch target changed during application.")


def _verify_temporary(parent_fd: int, plan: dict) -> None:
    try:
        temporary_stat = os.stat(
            plan["temporary_name"], dir_fd=parent_fd, follow_symlinks=False
        )
    except FileNotFoundError:
        raise ValueError("Staged patch file disappeared before replacement.") from None
    if (
        not stat.S_ISREG(temporary_stat.st_mode)
        or _directory_identity(temporary_stat) != plan["temporary_identity"]
    ):
        raise ValueError("Staged patch file changed before replacement.")


def _verify_installed(root_fd: int, plan: dict) -> None:
    _verify_parent_path(root_fd, plan)
    target_stat = os.stat(
        plan["target_name"], dir_fd=plan["parent_fd"], follow_symlinks=False
    )
    if (
        not stat.S_ISREG(target_stat.st_mode)
        or _directory_identity(target_stat) != plan["temporary_identity"]
    ):
        raise ValueError("Patch target changed during replacement.")


def _unlink_temporary(parent_fd: int, name: str) -> None:
    try:
        os.unlink(name, dir_fd=parent_fd)
    except FileNotFoundError:
        pass


def _cleanup_temporary_files(plans: list[dict]) -> list[str]:
    failures = []
    for plan in plans:
        name = plan.get("temporary_name")
        if not name:
            continue
        try:
            _unlink_temporary(plan["parent_fd"], name)
        except OSError as exc:
            failures.append(
                f"{plan['rel'].as_posix()} ({type(exc).__name__})"
            )
        else:
            plan["temporary_name"] = None
    return failures


def _cleanup_created_directories(
    created_dirs: list[tuple[int, str, str]],
) -> list[str]:
    failures = []
    for parent_fd, name, rel in reversed(created_dirs):
        try:
            os.rmdir(name, dir_fd=parent_fd)
        except FileNotFoundError:
            pass
        except OSError as exc:
            failures.append(f"{rel} ({type(exc).__name__})")
    return failures


def _rollback(root_fd: int, committed: list[dict]) -> list[str]:
    failures = []
    for plan in reversed(committed):
        parent_fd = plan["parent_fd"]
        try:
            if not _directory_is_beneath(root_fd, parent_fd):
                raise ValueError("Patch parent directory is no longer inside the workspace.")
            try:
                current_stat = os.stat(
                    plan["target_name"],
                    dir_fd=parent_fd,
                    follow_symlinks=False,
                )
            except FileNotFoundError:
                raise ValueError("Replaced patch target disappeared before rollback.")
            if (
                not stat.S_ISREG(current_stat.st_mode)
                or _directory_identity(current_stat) != plan["temporary_identity"]
            ):
                raise ValueError("Replaced patch target changed before rollback.")

            if plan["existed"]:
                rollback_name, _ = _create_temporary(
                    parent_fd, plan["before"], plan["permissions"]
                )
                try:
                    os.replace(
                        rollback_name,
                        plan["target_name"],
                        src_dir_fd=parent_fd,
                        dst_dir_fd=parent_fd,
                    )
                finally:
                    _unlink_temporary(parent_fd, rollback_name)
            else:
                os.unlink(plan["target_name"], dir_fd=parent_fd)
        except (OSError, ValueError, UnicodeError) as rollback_exc:
            failures.append(
                f"{plan['rel'].as_posix()} ({type(rollback_exc).__name__})"
            )
    return failures


def apply_changes(root: str | Path, changes: list[dict]) -> dict:
    root = Path(root).resolve()
    if not changes:
        return {
            "applied": False,
            "error": "Fix contains no actionable file changes.",
            "files": [],
            "diff": "",
        }

    groups = {}
    try:
        for change in changes:
            rel = safe_relative_path(str(change["path"]))
            original = change.get("original", "")
            replacement = change["replacement"]
            if (
                not isinstance(original, str)
                or not isinstance(replacement, str)
                or original == replacement
            ):
                raise ValueError(f"Invalid or no-op replacement for {rel.as_posix()}.")

            path_key = rel.as_posix().casefold()
            group = groups.setdefault(
                path_key, {"path": rel, "changes": [], "anchors": set()}
            )
            if original in group["anchors"]:
                raise ValueError(
                    f"Duplicate edit anchor for {rel.as_posix()}."
                )
            group["anchors"].add(original)
            group["changes"].append((original, replacement))
    except (ValueError, KeyError, OSError, UnicodeError) as exc:
        return {"applied": False, "error": str(exc), "files": [], "diff": ""}

    root_fd = None
    open_fds = []
    created_dirs = []
    plans = []
    committed = []
    applied = False
    error = None
    diffs = []
    try:
        directory_flags = _directory_open_flags()
        root_fd = os.open(root, directory_flags)
        open_fds.append(root_fd)
        if not stat.S_ISDIR(os.fstat(root_fd).st_mode):
                raise ValueError("Patch workspace is not a directory.")

        for group in groups.values():
                rel = group["path"]
                if not rel.parts:
                    raise ValueError("Patch path must identify a file.")

                parent_fd, parent_parts, parent_identities = _open_parent_directory(
                    root_fd, rel.parts[:-1], open_fds, created_dirs
                )
                target_name = _case_match(parent_fd, rel.parts[-1]) or rel.parts[-1]
                existed, before, permissions, signature = _read_target(
                    parent_fd, target_name
                )
                effective_rel = Path(*parent_parts, target_name)

                file_changes = group["changes"]
                if len(file_changes) > 1 and any(
                    not original for original, _ in file_changes
                ):
                    raise ValueError(
                        f"Empty original-text anchors cannot be combined for {rel.as_posix()}."
                    )

                spans = []
                for original, replacement in file_changes:
                    if not original:
                        if existed and before:
                            raise ValueError(
                                f"Refusing to overwrite non-empty existing file {rel.as_posix()} "
                                "without an exact original-text anchor."
                            )
                        start, end = 0, 0
                    else:
                        matches = _find_occurrences(before, original)
                        if len(matches) != 1:
                            raise ValueError(
                                f"Expected original text exactly once in {rel.as_posix()}."
                            )
                        start = matches[0]
                        end = start + len(original)
                    spans.append((start, end, replacement))

                spans.sort(key=lambda span: (span[0], span[1]))
                previous_end = -1
                for start, end, _ in spans:
                    if start < previous_end:
                        raise ValueError(
                            f"Patch contains overlapping changes for {rel.as_posix()}."
                        )
                    previous_end = end

                after = before
                for start, end, replacement in reversed(spans):
                    after = after[:start] + replacement + after[end:]
                if after == before:
                    raise ValueError(f"Patch contains a no-op change for {rel.as_posix()}.")

                plan = {
                    "parent_fd": parent_fd,
                    "parent_parts": parent_parts,
                    "parent_identities": parent_identities,
                    "target_name": target_name,
                    "rel": effective_rel,
                    "before": before,
                    "after": after,
                    "existed": existed,
                    "permissions": permissions,
                    "signature": signature,
                    "temporary_name": None,
                    "temporary_identity": None,
                }
                plans.append(plan)
                diffs.extend(
                    difflib.unified_diff(
                        before.splitlines(True),
                        after.splitlines(True),
                        fromfile=f"a/{effective_rel.as_posix()}",
                        tofile=f"b/{effective_rel.as_posix()}",
                    )
                )

        for plan in plans:
                _verify_parent_path(root_fd, plan)
                _verify_target_snapshot(plan["parent_fd"], plan)

        for plan in plans:
                plan["temporary_name"], plan["temporary_identity"] = _create_temporary(
                    plan["parent_fd"], plan["after"], plan["permissions"]
                )

        for plan in plans:
                _verify_parent_path(root_fd, plan)
                _verify_target_snapshot(plan["parent_fd"], plan)
                _verify_temporary(plan["parent_fd"], plan)

        for plan in plans:
                _verify_parent_path(root_fd, plan)
                _verify_target_snapshot(plan["parent_fd"], plan)
                _verify_temporary(plan["parent_fd"], plan)
                os.replace(
                    plan["temporary_name"],
                    plan["target_name"],
                    src_dir_fd=plan["parent_fd"],
                    dst_dir_fd=plan["parent_fd"],
                )
                plan["temporary_name"] = None
                committed.append(plan)
                _verify_installed(root_fd, plan)
                os.fsync(plan["parent_fd"])

        applied = True
    except (ValueError, KeyError, OSError, UnicodeError) as exc:
        if isinstance(exc, OSError):
                error = f"Could not stage or replace patch files ({type(exc).__name__})."
        else:
                error = str(exc)
        if root_fd is not None and committed:
                rollback_failures = _rollback(root_fd, committed)
                if rollback_failures:
                    error += " Rollback failed for " + ", ".join(rollback_failures) + "."
    finally:
        cleanup_failures = _cleanup_temporary_files(plans)
        if not applied:
                cleanup_failures.extend(_cleanup_created_directories(created_dirs))
        for file_fd in reversed(open_fds):
                try:
                    os.close(file_fd)
                except OSError as exc:
                    cleanup_failures.append(f"directory descriptor ({type(exc).__name__})")
        if cleanup_failures:
                cleanup_detail = (
                    "Temporary cleanup failed for "
                    if any("directory descriptor" not in failure for failure in cleanup_failures)
                    else "Cleanup failed for "
                )
                detail = ", ".join(cleanup_failures)
                if error is None:
                    error = cleanup_detail + detail + "."
                else:
                    error += " " + cleanup_detail + detail + "."

    if error is not None:
        return {"applied": False, "error": error, "files": [], "diff": ""}

    return {
        "applied": True,
        "error": None,
        "files": [plan["rel"].as_posix() for plan in plans],
        "diff": "".join(diffs),
    }
