import asyncio
from pathlib import Path
from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile
from api.schemas import InvestigationAccepted
from api.session_manager import MAX_LOG_BYTES, manager, validate_repository_path
from api.github import clone_public_github_repository, remove_managed_clone
from tools.repository_inspector import discover_files
from tools.security_utils import safe_relative_path

router = APIRouter()
SAMPLE_LOGS = {name: Path(__file__).resolve().parents[2] / "samples" / f"{name}_failure.log" for name in ("dependency", "build", "yaml", "test")}

async def _read_upload(upload: UploadFile, max_bytes: int) -> bytes:
    data = await upload.read(max_bytes + 1)
    if len(data) > max_bytes: raise HTTPException(413, "Uploaded file exceeds the size limit.")
    return data

@router.get("/samples")
async def samples():
    return [{"id":name,"filename":path.name} for name,path in SAMPLE_LOGS.items() if path.is_file()]

@router.post("", status_code=202, response_model=InvestigationAccepted)
async def create_investigation(repository_path: str | None = Form(None), repository_url: str | None = Form(None),
        log_file: UploadFile | None = File(None), sample_name: str | None = Form(None),
        workflow_path: str | None = Form(None), workflow_file: UploadFile | None = File(None),
        idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    has_path = bool(repository_path and repository_path.strip())
    has_url = bool(repository_url and repository_url.strip())
    if has_path == has_url:
        raise HTTPException(422, "Provide exactly one repository directory path or public GitHub URL.")

    if log_file is not None:
        raw_log = await _read_upload(log_file, MAX_LOG_BYTES)
        sample = False
    elif sample_name in SAMPLE_LOGS:
        raw_log = SAMPLE_LOGS[sample_name].read_bytes(); sample = True
    else:
        raise HTTPException(422, "Upload a failure log or select one of the built-in sample logs.")
    try: log_text = raw_log.decode("utf-8-sig")
    except UnicodeDecodeError as exc: raise HTTPException(400, "Failure log must be UTF-8 text.") from exc
    if not log_text.strip(): raise HTTPException(422, "Failure log is empty.")

    uploaded = None
    if workflow_file is not None:
        if Path(workflow_file.filename or "workflow.yml").suffix.lower() not in (".yml", ".yaml"):
            raise HTTPException(400, "Workflow upload must be a .yml or .yaml file.")
        uploaded = await _read_upload(workflow_file, 250_000)

    if idempotency_key and idempotency_key in manager.idempotency:
        existing = manager.get(manager.idempotency[idempotency_key])
        if existing: return InvestigationAccepted(id=existing.id, status=existing.status, sample=existing.sample)

    source_url = None
    if has_url:
        try:
            repo, source_url = await asyncio.to_thread(clone_public_github_repository, repository_url or "")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(422, str(exc)[:1500]) from exc
    else:
        try: repo = validate_repository_path(repository_path or "")
        except (OSError, ValueError) as exc: raise HTTPException(400, str(exc)) from exc

    try:
        selected_workflow = workflow_path.strip() if workflow_path else None
        if uploaded is not None:
            if selected_workflow:
                candidates = [selected_workflow]
            else:
                candidates = [p.relative_to(repo).as_posix() for p in discover_files(repo, log=log_text)
                              if p.relative_to(repo).as_posix().lower().startswith(".github/workflows/") and p.suffix.lower() in (".yml", ".yaml")]
            matching = []
            for candidate in candidates:
                try:
                    rel = safe_relative_path(candidate); path = (repo / rel).resolve()
                    if (repo == path or repo in path.parents) and path.is_file():
                        content = path.read_bytes()
                        if content.replace(b"\r\n", b"\n") == uploaded.replace(b"\r\n", b"\n"): matching.append(rel.as_posix())
                except (OSError, ValueError): continue
            if len(matching) != 1:
                raise HTTPException(400, "Workflow upload must match exactly one workflow file in the selected repository. Supply its relative path if the repository has multiple workflows.")
            selected_workflow = matching[0]
        elif selected_workflow:
            try:
                rel = safe_relative_path(selected_workflow); path = (repo / rel).resolve()
                if not (repo == path or repo in path.parents) or not path.is_file(): raise ValueError("Workflow file must exist inside the repository.")
                selected_workflow = rel.as_posix()
            except (OSError, ValueError) as exc: raise HTTPException(400, str(exc)) from exc
        session = await manager.start(repo, log_text, selected_workflow, sample, idempotency_key, source_url)
    except Exception as exc:
        if source_url: remove_managed_clone(repo)
        if isinstance(exc, HTTPException): raise
        raise HTTPException(500, f"Could not start agent workflow: {type(exc).__name__}") from exc
    if source_url and Path(session.repository) != repo:
        remove_managed_clone(repo)
    return InvestigationAccepted(id=session.id, status=session.status, sample=session.sample)

@router.get("/{investigation_id}")
async def get_investigation(investigation_id: str):
    session = manager.get(investigation_id)
    if not session: raise HTTPException(404, "Investigation not found.")
    return {"id":session.id,"repository":session.repository_url or session.repository,"repository_path":session.repository,"repository_url":session.repository_url,"status":session.status,"sample":session.sample,
            "created_at":session.created_at,"updated_at":session.updated_at,"outcome":session.outcome,
            "approval_preview":session.approval_preview,"events":session.events,"original_log":session.original_log}

@router.get("/{investigation_id}/status")
async def status(investigation_id: str):
    session = manager.get(investigation_id)
    if not session: raise HTTPException(404, "Investigation not found.")
    return {"id":session.id,"status":session.status,"updated_at":session.updated_at,
            "attempts":sum(item.get("strategy") != "not-run" for item in (session.outcome or {}).get("attempts", [])),"approval_required":session.status == "awaiting_approval"}

@router.get("/{investigation_id}/events")
async def events(investigation_id: str, after: int = 0):
    session = manager.get(investigation_id)
    if not session: raise HTTPException(404, "Investigation not found.")
    items = [event for event in session.events if event["sequence"] > after]
    return {"events":items,"next":items[-1]["sequence"] if items else after}

@router.get("/{investigation_id}/diff")
async def diff(investigation_id: str):
    session = manager.get(investigation_id)
    if not session: raise HTTPException(404, "Investigation not found.")
    outcome_diff = (session.outcome or {}).get("diff", "")
    attempt_files = (((session.outcome or {}).get("attempts", [{}])[-1].get("patch_application", {}) or {}).get("files", []))
    preview = session.approval_preview or {}
    changes = (session.outcome or {}).get("changes", []) or (session.approval_preview or {}).get("changes", [])
    return {"diff":outcome_diff or preview.get("diff", ""),
            "files":(session.outcome or {}).get("application_result", {}).get("files", []) or attempt_files or preview.get("files", []),
            "changes":changes}

@router.get("/{investigation_id}/validation")
async def validation(investigation_id: str):
    session = manager.get(investigation_id)
    if not session: raise HTTPException(404, "Investigation not found.")
    return (session.outcome or {}).get("validation") or (session.approval_preview or {}).get("validation", {})

