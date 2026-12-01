from fastapi import APIRouter
from api.session_manager import manager

router = APIRouter()

@router.get("/history")
async def history(category: str | None = None, status: str | None = None, date_from: str | None = None, date_to: str | None = None):
    rows = []
    for session in manager.history():
        outcome = session.outcome or {}
        diagnosis = outcome.get("diagnosis", {})
        row = {"id":session.id,"repository":session.repository_url or session.repository,"status":session.status,"created_at":session.created_at,
               "category":diagnosis.get("category"),"root_cause":diagnosis.get("root_cause"),
               "attempts":sum(item.get("strategy") != "not-run" for item in outcome.get("attempts", [])),"approved":outcome.get("approval_status") == "approved",
               "sample":session.sample}
        if category and row["category"] != category: continue
        if status and row["status"] != status: continue
        if date_from and row["created_at"][:10] < date_from: continue
        if date_to and row["created_at"][:10] > date_to: continue
        rows.append(row)
    return {"items":rows,"total":len(rows)}

@router.get("/dashboard")
async def dashboard():
    sessions = manager.history()
    categories = {key:0 for key in ("dependency","build error","yaml/configuration","test failure","ambiguous","unknown")}
    successful = failed_validation = pending = 0
    recent_events = []
    for session in sessions:
        outcome = session.outcome or {}
        category = outcome.get("diagnosis", {}).get("category")
        if category in categories: categories[category] += 1
        if session.status == "applied": successful += 1
        if outcome.get("validation", {}).get("passed") is False: failed_validation += 1
        if session.status == "awaiting_approval": pending += 1
        recent_events.extend({**event,"investigation_id":session.id,"repository":session.repository_url or session.repository} for event in session.events[-5:])
    recent_events.sort(key=lambda e:e["timestamp"], reverse=True)
    return {"total_investigations":len(sessions),"successful_remediations":successful,
            "failed_validations":failed_validation,"pending_approvals":pending,
            "failure_categories":[{"category":k,"count":v} for k,v in categories.items()],
            "recent_investigations":[{"id":s.id,"repository":s.repository_url or s.repository,"status":s.status,"created_at":s.created_at,
                "category":(s.outcome or {}).get("diagnosis",{}).get("category"),"root_cause":(s.outcome or {}).get("diagnosis",{}).get("root_cause")} for s in sessions[:8]],
            "agent_activity":recent_events[:20]}
