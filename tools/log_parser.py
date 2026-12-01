"""Conservative extraction of useful CI log lines; log text is untrusted."""
import re
from pathlib import Path
from tools.security_utils import redact_secrets

ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
ERROR_PATTERNS = re.compile(r"(\b(?:error|failed|failure|exception|fatal)\b|\b[A-Za-z]+(?:Error|Exception)\b|not found|no matching distribution|cannot find module|exit code\s+[1-9]|##\[error\]|no tests ran|collected\s+0\s+items|\bFAILED\s+\S+::|ERROR\s+collecting)", re.I)
TEST_DIAGNOSTIC = re.compile(r"(\bFAILED\s+\S+::|\bERROR\s+collecting|AssertionError|pytest\.outcomes\.Failed|short test summary info|\b\d+\s+failed\b|no tests ran|collected\s+0\s+items|ImportError|ModuleNotFoundError)", re.I)
def redact(text: str) -> str:
    return redact_secrets(text)

def extract_errors(text: str, limit: int = 30) -> list[str]:
    normalized = [ANSI_ESCAPE.sub("", line).strip() for line in text.splitlines()]
    # GitHub's echoed `pytest ... | tee -a logs/failure.log` command is context,
    # not itself evidence that a test failed.
    lines = [redact(line) for line in normalized
             if line and not re.search(r"(?:##\[group\]Run\s+)?pytest\b.*\btee\b", line, re.I)
             and ERROR_PATTERNS.search(line)]
    # Keep the actionable diagnostic when CI logs end with generic cleanup or
    # artifact-upload errors. The previous tail-only selection often discarded
    # pytest's "collected 0 items" message and retained only exit code 5.
    priority = re.compile(r"(no tests ran|collected\s+0\s+items|error collecting|failed to collect|\btraceback\b|\bFAILED\s+\S+::|assertionerror|modulenotfounderror|no matching distribution|could not find a version|syntaxerror|##\[error\].*(?:exit code|process completed))", re.I)
    selected = []
    for line in lines:
        if priority.search(line) and line not in selected:
            selected.append(line)
    for line in lines:
        if line not in selected:
            selected.append(line)
        if len(selected) >= limit:
            break
    return selected[:limit]

def extract_test_failure_context(text: str, limit: int = 24) -> list[str]:
    """Keep failed test names and nearby assertion/traceback details together."""
    lines = [ANSI_ESCAPE.sub("", redact(line.rstrip())) for line in text.splitlines()]
    markers = [i for i, line in enumerate(lines) if TEST_DIAGNOSTIC.search(line)]
    selected, seen = [], set()
    for index in markers:
        for i in range(max(0, index - 2), min(len(lines), index + 5)):
            line = lines[i].strip()
            if line and i not in seen:
                selected.append(line)
                seen.add(i)
                if len(selected) >= limit:
                    return selected
    return selected

def read_log(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace")
