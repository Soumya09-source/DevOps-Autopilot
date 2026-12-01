"""Path, file-type, and secret filtering for untrusted repository inputs."""
from pathlib import Path, PurePosixPath
import re

EXCLUDED_DIRS = {".git", ".hg", ".svn", ".aws", ".ssh", ".azure", ".gnupg", "node_modules", ".venv", "venv", "env", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "dist", "build", "target", "coverage", ".next", ".tox"}
EXCLUDED_NAMES = {".env", ".env.local", ".env.production", ".npmrc", ".pypirc", ".netrc", ".dockerconfigjson", "id_rsa", "id_ed25519", "credentials", "secrets.json", "kubeconfig"}
EXCLUDED_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".keystore", ".crt", ".cer", ".der", ".tfstate", ".tfvars"}
SECRET = re.compile(r"(?i)(\b[\w-]*(?:api[_-]?key|token|password|passwd|secret|authorization)[\w-]*\b\s*[:=]\s*)([^\s,;]+)|\bBearer\s+[A-Za-z0-9._~+/=-]{12,}|\b(?:gh[pousr]_[A-Za-z0-9]{20,}|AIza[\w-]{30,})\b")

def safe_relative_path(value: str) -> Path:
    normalized = value.replace("\\", "/")
    pure = PurePosixPath(normalized)
    if pure.is_absolute() or any(part in ("..", "") for part in pure.parts) or (pure.parts and ":" in pure.parts[0]):
        raise ValueError("Patch path must be a relative path inside the repository.")
    path = Path(*pure.parts)
    if any(part.lower() in EXCLUDED_DIRS for part in pure.parts) or path.name.lower() in EXCLUDED_NAMES or path.suffix.lower() in EXCLUDED_SUFFIXES:
        raise ValueError("Patch targets an excluded or sensitive path.")
    return path

def redact_secrets(text: str) -> str:
    return SECRET.sub(lambda m: (m.group(1) + "[REDACTED]") if m.group(1) else "[REDACTED]", text)

def excluded_path(relative: Path) -> bool:
    name = relative.name.lower()
    secret_named = ("secret" in name or "credential" in name or name.startswith("service-account")) and not name.endswith((".py", ".md", ".example"))
    return any(p.lower() in EXCLUDED_DIRS for p in relative.parts) or name in EXCLUDED_NAMES or name.startswith(".env") or secret_named or relative.suffix.lower() in EXCLUDED_SUFFIXES
