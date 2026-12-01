from importlib.util import find_spec
from fastapi import APIRouter
from api.schemas import HealthResponse

router = APIRouter()

@router.get("/health", response_model=HealthResponse)
async def health():
    ready = all(find_spec(name) is not None for name in ("agents.repository_agent", "langgraph"))
    return HealthResponse(status="ok", agent_ready=find_spec("agents.repository_agent") is not None,
                          langgraph_ready=find_spec("langgraph") is not None)
