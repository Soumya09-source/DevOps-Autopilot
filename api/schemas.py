from typing import Any, Literal
from pydantic import BaseModel, Field

FailureCategory = Literal["dependency", "yaml/configuration", "build error", "test failure", "ambiguous", "unknown"]
AgentStatus = Literal["queued", "running", "awaiting_approval", "resuming", "applied", "rejected", "unresolved", "failed"]

class HealthResponse(BaseModel):
    status: str
    agent_ready: bool
    langgraph_ready: bool

class InvestigationAccepted(BaseModel):
    id: str
    status: AgentStatus
    sample: bool = False

class ApprovalRequest(BaseModel):
    decision: Literal["approve", "reject"]
    request_id: str = Field(min_length=8, max_length=80)

class EventRecord(BaseModel):
    sequence: int
    timestamp: str
    type: str
    message: str
    payload: dict[str, Any] = Field(default_factory=dict)

class InvestigationSummary(BaseModel):
    id: str
    repository: str
    status: AgentStatus
    created_at: str
    category: FailureCategory | None = None
    root_cause: str | None = None
    attempts: int = 0
    approved: bool | None = None
