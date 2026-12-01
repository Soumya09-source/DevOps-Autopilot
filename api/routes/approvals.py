from fastapi import APIRouter, Header, HTTPException
from api.session_manager import manager

router = APIRouter()

async def _decide(investigation_id: str, decision: str, request_id: str):
    try: session = await manager.decide(investigation_id, decision, request_id)
    except KeyError as exc: raise HTTPException(404, str(exc)) from exc
    except RuntimeError as exc: raise HTTPException(409, str(exc)) from exc
    return {"id":session.id,"status":session.status,"decision":decision}

@router.post("/{investigation_id}/approve", status_code=202)
async def approve(investigation_id: str, request_id: str = Header(..., alias="Idempotency-Key")):
    return await _decide(investigation_id, "approve", request_id)

@router.post("/{investigation_id}/reject", status_code=202)
async def reject(investigation_id: str, request_id: str = Header(..., alias="Idempotency-Key")):
    return await _decide(investigation_id, "reject", request_id)
