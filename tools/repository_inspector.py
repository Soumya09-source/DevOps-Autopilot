"""Bounded, relevant-file repository inspection with secret and binary exclusion."""
from pathlib import Path
import os
from tools.security_utils import excluded_path, redact_secrets, EXCLUDED_DIRS
from tools.log_parser import extract_errors

MANIFESTS = {"requirements.txt", "pyproject.toml", "setup.py", "setup.cfg", "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "pytest.ini", "tox.ini", "setup.cfg", "Makefile", "justfile", "go.mod", "Cargo.toml", "pom.xml", "build.gradle", "build.gradle.kts", "*.csproj", "Gemfile", "composer.json"}
SOURCE_DIRS = {"src", "app", "lib", "tests", "test", "scripts", ".github"}
MAX_FILE_BYTES, MAX_CONTEXT_BYTES, MAX_FILES = 180_000, 500_000, 80
LARGE_MANIFESTS = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "cargo.lock", "composer.lock"}

def discover_files(repo: str | Path, workflow_path: str | None = None, log: str = "") -> list[Path]:
    root = Path(repo).resolve(strict=True)
    if not root.is_dir(): raise ValueError("Repository path must be a directory.")
    found = []
    requested = (root / workflow_path).resolve() if workflow_path else None
    for directory, dirs, names in os.walk(root, followlinks=False):
        base = Path(directory)
        dirs[:] = [d for d in dirs if d.lower() not in EXCLUDED_DIRS and not (base / d).is_symlink()]
        for name in names:
            path = base / name
            rel = path.relative_to(root)
            if path.is_symlink() or excluded_path(rel): continue
            try:
                if path.stat().st_size > (2_000_000 if name.lower() in LARGE_MANIFESTS else MAX_FILE_BYTES): continue
            except OSError: continue
            suffix = path.suffix.lower()
            selected = path.name.lower() in MANIFESTS or path.name.lower().endswith(".csproj") or (len(rel.parts) == 1 and suffix in {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".cs", ".rb", ".php", ".cpp", ".c", ".h", ".sh"}) or (rel.parts and rel.parts[0] in SOURCE_DIRS and suffix in {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".go", ".rs", ".java", ".kt", ".cs", ".rb", ".php", ".cpp", ".c", ".h"})
            if requested and requested == path.resolve(): selected = True
            if selected: found.append(path)
    return sorted(found, key=lambda p: (0 if p.name.lower() in MANIFESTS else 1, str(p).lower()))[:MAX_FILES]

def inspect_repository(repo: str | Path, log: str, workflow_path: str | None = None) -> dict:
    root = Path(repo).resolve(strict=True)
    paths = discover_files(root, workflow_path, log)
    chunks, manifest_info, used = [], [], 0
    for path in paths:
        try:
            raw = path.read_bytes()
            if b"\x00" in raw: continue
            content = redact_secrets(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError): continue
        rel = path.relative_to(root).as_posix()
        if path.name.lower() in MANIFESTS: manifest_info.append({"path": rel, "excerpt": content[:3000]})
        block = f"\n--- {rel} ---\n{content[:min(len(content), 14000)]}"
        if used + len(block) > MAX_CONTEXT_BYTES: break
        chunks.append(block); used += len(block)
    file_sizes = {p.relative_to(root).as_posix(): p.stat().st_size for p in paths}
    return {"root": str(root), "project_types": _project_types(paths), "files": [p.relative_to(root).as_posix() for p in paths],
            "file_sizes": file_sizes,
            "manifests": manifest_info, "context": "\n".join(chunks), "log_evidence": extract_errors(log),
            "workflow_path": workflow_path}

def _project_types(paths):
    names = {p.name.lower() for p in paths}
    types = []
    if names & {"requirements.txt", "pyproject.toml", "setup.py", "setup.cfg"}: types.append("python")
    if "package.json" in names: types.append("node")
    if "go.mod" in names: types.append("go")
    if "cargo.toml" in names: types.append("rust")
    if "pom.xml" in names or "build.gradle" in names or "build.gradle.kts" in names: types.append("java")
    if any(n.endswith(".csproj") for n in names): types.append("dotnet")
    if "gemfile" in names: types.append("ruby")
    if "composer.json" in names: types.append("php")
    if any(".github/workflows" in p.as_posix() for p in paths): types.append("github-actions")
    return types or ["unknown"]
