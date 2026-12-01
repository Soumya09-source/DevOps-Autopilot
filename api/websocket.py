import os
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from api.session_manager import manager

router = APIRouter()

@router.websocket("/ws/investigations/{investigation_id}")
async def investigation_events(websocket: WebSocket, investigation_id: str, after: int = 0):
    allowed = {item.strip() for item in os.getenv("DEVOPS_FRONTEND_ORIGINS", "http://localhost:5173").split(",") if item.strip()}
    origin = websocket.headers.get("origin")
    if origin and origin not in allowed:
        await websocket.close(code=4403, reason="Origin is not allowed")
        return
    session = manager.get(investigation_id)
    if not session:
        await websocket.close(code=4404, reason="Investigation not found")
        return
    await websocket.accept()
    sequence = after
    try:
        while True:
            items = await manager.wait_events(session, sequence, timeout=20)
            for event in items:
                await websocket.send_json(event); sequence = event["sequence"]
            if session.status in {"applied", "application_failed", "rejected", "unresolved", "failed"} and not items: break
            if not items: await websocket.send_json({"type":"heartbeat","sequence":sequence})
    except WebSocketDisconnect:
        return
