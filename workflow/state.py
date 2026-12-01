from typing import TypedDict, Any
class AgentState(TypedDict, total=False):
    log: str
    workflow: str
    diagnosis: dict[str, Any]
    attempt: int
    strategy: str
    previous_strategy: str
    reason: str
    feedback: str
    prompt: str
    fix: dict[str, Any]
    validation: dict[str, Any]
    history: list[dict[str, Any]]
    repository: str
    repository_path: str
    original_state: dict[str, Any]
    repo_context: dict[str, Any]
    workflow_path: str
    latest: dict[str, Any]
    changes: list[dict[str, Any]]
    diff: str
    report_dir: str
    max_attempts: int
    validation_status: str
    approval_status: str
    remediation_status: str
    session_id: str
    application_result: dict[str, Any]
