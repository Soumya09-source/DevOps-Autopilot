"""Async API session manager around the existing repository agent and approval graph."""
import asyncio, json, os, re, threading, uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from tools.security_utils import redact_secrets

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STORE_DIR = PROJECT_ROOT / "storage" / "api_sessions"
MAX_LOG_BYTES = 1_000_000
TERMINAL = {"applied", "application_failed", "rejected", "unresolved", "failed"}

def _now(): return datetime.now(timezone.utc).isoformat()

def allowed_repository_roots() -> list[Path]:
    value = os.getenv("DEVOPS_ALLOWED_REPO_ROOTS", "").strip()
    if value:
        candidates = [Path(item.strip()).expanduser().resolve() for item in value.split(os.pathsep) if item.strip()]
    else:
        candidates = [(Path.home() / "Documents" / "Codex").resolve()]
    return [path for path in candidates if path.exists() and path.is_dir()]

def validate_repository_path(value: str) -> Path:
    candidate = Path(value).expanduser().resolve(strict=True)
    if not candidate.is_dir(): raise ValueError("Repository path must be a directory.")
    roots = allowed_repository_roots()
    if not any(candidate == root or root in candidate.parents for root in roots):
        raise ValueError("Repository path is outside the configured DEVOPS_ALLOWED_REPO_ROOTS.")
    return candidate

def _public_outcome(outcome: dict | None) -> dict | None:
    if not outcome: return None
    attempts = []
    for item in outcome.get("attempts", []):
        attempts.append({key: item.get(key) for key in ("attempt", "strategy", "previous_strategy", "previous_feedback", "reason", "prompt", "diagnosis", "fix", "changes", "patch_application", "diff", "validation")})
    public = {key: outcome.get(key) for key in ("status", "run_id", "repository", "diagnosis", "attempts", "fix", "changes", "diff", "validation", "approval_status", "application_result", "report_dir")}
    context = outcome.get("repo_context") or {}
    excerpts = []
    for block in str(context.get("context", "")).split("\n--- ")[1:13]:
        path, separator, content = block.partition(" ---\n")
        if separator: excerpts.append({"path": path[:300], "content": content})
    public["repository_analysis"] = {key: context.get(key) for key in ("project_types", "files", "manifests", "log_evidence", "workflow_path")}
    public["repository_analysis"]["source_excerpts"] = excerpts
    return public

@dataclass
class Session:
    id: str
    repository: str
    repository_url: str | None = None
    original_log: str = ""
    sample: bool = False
    status: str = "queued"
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    events: list[dict] = field(default_factory=list)
    outcome: dict | None = None
    approval_preview: dict | None = None
    decision: str | None = None
    waiting_for_decision: bool = False
    decision_signal: threading.Event = field(default_factory=threading.Event)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    task: asyncio.Task | None = None
    idempotency_key: str | None = None
    decision_request_id: str | None = None

class SessionManager:
    def __init__(self):
        self.sessions: dict[str, Session] = {}
        self.idempotency: dict[str, str] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self._lock = asyncio.Lock()
        self._load_saved()

    def _load_saved(self):
        STORE_DIR.mkdir(parents=True, exist_ok=True)
        for path in STORE_DIR.glob("*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                session = Session(id=record["id"], repository=record.get("repository", ""), repository_url=record.get("repository_url"), sample=record.get("sample", False),
                                  status=record.get("status", "unresolved"), created_at=record.get("created_at", _now()),
                                  updated_at=record.get("updated_at", _now()), events=record.get("events", []),
                                  outcome=record.get("outcome"), approval_preview=record.get("approval_preview"), idempotency_key=record.get("idempotency_key"),
                                  decision=record.get("decision"), decision_request_id=record.get("decision_request_id"),
                                  original_log=(STORE_DIR / f"{record['id']}.log").read_text(encoding="utf-8") if re.fullmatch(r"[A-Za-z0-9_-]{1,100}", record["id"]) and (STORE_DIR / f"{record['id']}.log").is_file() else "")
                if session.status == "running":
                    session.status = "failed"
                    session.events.append({"sequence":len(session.events)+1,"timestamp":_now(),"type":"recovered","message":"The API process restarted during this investigation. Start a new investigation.","payload":{}})
                elif session.status == "resuming" and session.decision:
                    session.events.append({"sequence":len(session.events)+1,"timestamp":_now(),"type":"recovered","message":"Approval decision will resume from the saved LangGraph checkpoint.","payload":{}})
                self.sessions[session.id] = session
                if session.idempotency_key: self.idempotency[session.idempotency_key] = session.id
            except (OSError, ValueError, KeyError, json.JSONDecodeError): continue

    async def recover_pending_resumes(self):
        """Resume decisions persisted just before an API process stopped."""
        self.loop = asyncio.get_running_loop()
        for session in list(self.sessions.values()):
            if session.status == "resuming" and session.decision_request_id and session.approval_preview:
                decision = session.decision or "reject"
                session.task = asyncio.create_task(self._resume_checkpoint(session, decision))

    def _persist(self, session: Session):
        STORE_DIR.mkdir(parents=True, exist_ok=True)
        if session.original_log:
            session.original_log = redact_secrets(session.original_log)
            log_path = STORE_DIR / f"{session.id}.log"
            if not log_path.exists(): log_path.write_text(session.original_log, encoding="utf-8")
        session.updated_at = _now()
        record = {"id":session.id,"repository":session.repository,"repository_url":session.repository_url,"sample":session.sample,"status":session.status,
                  "created_at":session.created_at,"updated_at":session.updated_at,"events":session.events,
                  "outcome":_public_outcome(session.outcome),"approval_preview":session.approval_preview,
                  "idempotency_key":session.idempotency_key,"decision":session.decision,
                  "decision_request_id":session.decision_request_id}
        target = STORE_DIR / f"{session.id}.json"; temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(record, indent=2), encoding="utf-8"); temp.replace(target)

    async def _event(self, session: Session, message: str, event_type: str | None = None, payload: dict | None = None):
        safe_message = redact_secrets(str(message))[:4000]
        session.events.append({"sequence":len(session.events)+1,"timestamp":_now(),"type":event_type or _event_type(safe_message),"message":safe_message,"payload":payload or {}})
        if len(session.events) > 1000: session.events = session.events[-1000:]
        async with session.condition: session.condition.notify_all()
        self._persist(session)

    def _thread_event(self, session, message, event_type=None, payload=None):
        if self.loop and not self.loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._event(session, message, event_type, payload), self.loop).result(timeout=15)

    async def start(self, repository: Path, log_text: str, workflow_path: str | None = None, sample: bool = False, idempotency_key: str | None = None, repository_url: str | None = None) -> Session:
        self.loop = asyncio.get_running_loop()
        async with self._lock:
            if idempotency_key and idempotency_key in self.idempotency:
                existing = self.sessions.get(self.idempotency[idempotency_key])
                if existing: return existing
            session = Session(id=uuid.uuid4().hex, repository=str(repository), repository_url=repository_url, original_log=redact_secrets(log_text), sample=sample, idempotency_key=idempotency_key)
            self.sessions[session.id] = session
            if idempotency_key: self.idempotency[idempotency_key] = session.id
            self._persist(session)
            await self._event(session, "Investigation queued", "queued", {"sample":sample})
            session.task = asyncio.create_task(self._run(session, log_text, workflow_path))
            return session

    async def _run(self, session: Session, log_text: str, workflow_path: str | None):
        session.status = "running"; await self._event(session, "Investigation started", "started")
        loop = asyncio.get_running_loop()
        def emit(message): self._thread_event(session, message)
        def approval_decider(preview):
            future = asyncio.run_coroutine_threadsafe(self._approval_wait(session, preview), loop)
            future.result(timeout=20)
            if not session.decision_signal.wait(timeout=24 * 60 * 60):
                session.decision = "reject"
            return session.decision or "reject"
        try:
            from agents.repository_agent import run_repository_agent
            outcome = await asyncio.to_thread(run_repository_agent, str(session.repository), log_text, workflow_path,
                3, emit, approval_decider, session.id)
            session.outcome = _public_outcome(outcome)
            session.status = outcome["status"]
            await self._event(session, f"Investigation finished: {session.status}", "completed", {"status":session.status})
        except Exception as exc:
            session.status = "failed"
            await self._event(session, f"Investigation failed: {type(exc).__name__}: {exc}", "failed")
        finally:
            session.waiting_for_decision = False
            self._persist(session)

    async def _approval_wait(self, session: Session, preview: dict):
        session.status = "awaiting_approval"; session.waiting_for_decision = True
        session.approval_preview = preview
        await self._event(session, "Developer approval required", "approval_required", preview)

    async def decide(self, session_id: str, decision: str, request_id: str):
        session = self.sessions.get(session_id)
        if not session: raise KeyError("Investigation not found.")
        async with self._lock:
            if session.decision_request_id == request_id and (session.decision == decision or session.status in {"resuming", "applied", "rejected", "failed"}): return session
            if session.status != "awaiting_approval": raise RuntimeError("Investigation is not awaiting approval.")
            if session.decision is not None: raise RuntimeError("An approval decision was already submitted.")
            session.decision = decision
            session.decision_request_id = request_id
            session.status = "resuming"
            await self._event(session, f"Developer decision received: {decision}", "approval_decision", {"request_id":request_id,"decision":decision})
            if session.waiting_for_decision:
                session.decision_signal.set()
            else:
                session.task = asyncio.create_task(self._resume_checkpoint(session, decision))
        return session

    async def _resume_checkpoint(self, session: Session, decision: str):
        await self._event(session, "Resuming saved LangGraph checkpoint", "resuming")
        def emit(message): self._thread_event(session, message)
        try:
            from agents.repository_agent import resume_repository_approval
            outcome = await asyncio.to_thread(resume_repository_approval, session.id, decision, emit)
            session.outcome = _public_outcome(outcome); session.status = outcome["status"]
            await self._event(session, f"Investigation finished: {session.status}", "completed", {"status":session.status})
        except Exception as exc:
            session.status = "failed"; await self._event(session, f"Could not resume approval: {type(exc).__name__}: {exc}", "failed")
        finally: self._persist(session)

    def get(self, session_id: str) -> Session | None:
        session = self.sessions.get(session_id)
        if session: return session
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", session_id): return None
        report_path = PROJECT_ROOT / "storage" / "remediations" / session_id / "final-report.json"
        try: outcome = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError): return None
        return Session(id=session_id, repository=outcome.get("repository", ""), status=outcome.get("status", "unresolved"),
                       created_at=session_id, outcome=_public_outcome(outcome))

    def history(self):
        rows = dict(self.sessions)
        history_path = PROJECT_ROOT / "storage" / "history.json"
        try: legacy = json.loads(history_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError): legacy = []
        for record in legacy if isinstance(legacy, list) else []:
            run_id = record.get("run_id") if isinstance(record, dict) else None
            if not run_id or run_id in rows: continue
            report = self.get(str(run_id))
            if report: rows[report.id] = report
        return sorted(rows.values(), key=lambda s:s.created_at, reverse=True)

    async def wait_events(self, session: Session, after: int, timeout: float = 20):
        async def available(): return [event for event in session.events if event["sequence"] > after]
        current = await available()
        if current: return current
        try:
            async with session.condition: await asyncio.wait_for(session.condition.wait(), timeout=timeout)
        except asyncio.TimeoutError: return []
        return await available()

def _event_type(message: str) -> str:
    text = message.lower()
    if "feedback refinement" in text: return "feedback_refinement"
    if "remediation skipped" in text: return "remediation_skipped"
    if "approved fix applied" in text or "approved fix could not be applied" in text: return "repository_update"
    if re.match(r"attempt\s+\d+", text): return "retry"
    if "repository inspection" in text: return "repository_inspection"
    if "failure analysis" in text: return "failure_analysis"
    if "prompt strategy" in text: return "prompt_strategy"
    if "fix generation" in text: return "fix_generation"
    if "isolated repository" in text or "patch application" in text: return "patch_application"
    if "validation completed" in text or "validation not_run" in text: return "validation"
    if "approval requested" in text: return "approval_required"
    return "agent_activity"

manager = SessionManager()
