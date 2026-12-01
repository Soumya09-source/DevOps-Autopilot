"""Fresh per-attempt repository copy, excluding secrets, caches, binaries and VCS data."""
from contextlib import contextmanager
from pathlib import Path
import os
import shutil, tempfile
from tools.security_utils import excluded_path, EXCLUDED_DIRS

MAX_COPY_FILES, MAX_COPY_BYTES = 5000, 40 * 1024 * 1024

@contextmanager
def isolated_copy(repository: str | Path):
    source = Path(repository).resolve(strict=True)
    if not source.is_dir(): raise ValueError("Repository must be a directory.")
    with tempfile.TemporaryDirectory(prefix="devops-agent-") as temp:
        try: Path(temp).chmod(0o755)
        except OSError: pass
        dest = Path(temp) / "repo"
        dest.mkdir()
        mapping, count, total = {}, 0, 0
        for directory, dirs, names in os.walk(source, followlinks=False):
            base = Path(directory)
            dirs[:] = [d for d in dirs if d.lower() not in EXCLUDED_DIRS and d.lower() != ".devops-agent-venv" and not (base / d).is_symlink()]
            for name in names:
                path = base / name
                relative = path.relative_to(source)
                if path.is_symlink() or excluded_path(relative): continue
                try: size = path.stat().st_size
                except OSError: continue
                if size > 2_000_000 or count >= MAX_COPY_FILES or total + size > MAX_COPY_BYTES: continue
                try:
                    data = path.read_bytes()
                    if b"\x00" in data: continue
                    target = dest / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    try:
                        target.chmod(0o644 | (path.stat().st_mode & 0o111))
                        target.parent.chmod(0o755)
                    except OSError: pass
                except OSError: continue
                mapping[str(path)] = str(target); count += 1; total += size
        yield {"source": source, "path": dest, "mapping": mapping}

def tree_digest(root: str | Path) -> str:
    """Hash relative names and contents for optimistic concurrency checks."""
    import hashlib
    root = Path(root).resolve()
    digest = hashlib.sha256()
    import os
    entries = []
    for directory, dirs, names in os.walk(root, followlinks=False):
        base = Path(directory)
        dirs[:] = [d for d in dirs if d.lower() not in EXCLUDED_DIRS and d.lower() != ".devops-agent-venv" and not (base / d).is_symlink()]
        for name in names:
            path = base / name
            relative = path.relative_to(root)
            if path.is_symlink() or excluded_path(relative): continue
            entries.append(path)
    for path in sorted(entries):
        relative = path.relative_to(root)
        digest.update(relative.as_posix().encode()); digest.update(b"\0")
        try:
            info = path.stat()
            if info.st_size <= 10_000_000: digest.update(path.read_bytes())
            else: digest.update(f"large-file:{info.st_size}:{info.st_mtime_ns}".encode())
        except OSError: digest.update(b"<unreadable>")
        digest.update(b"\0")
    return digest.hexdigest()
