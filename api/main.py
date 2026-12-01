"""Local FastAPI server for the existing LangGraph DevOps agent."""
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from api.routes import approvals, health, history, investigations
from api.websocket import router as websocket_router

@asynccontextmanager
async def lifespan(_app):
    from api.session_manager import manager
    await manager.recover_pending_resumes()
    yield

app = FastAPI(title="DevOps Autopilot API", version="1.0.0", lifespan=lifespan)
origins = [item.strip() for item in os.getenv("DEVOPS_FRONTEND_ORIGINS", "http://localhost:5173").split(",") if item.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False, allow_methods=["GET","POST"], allow_headers=["Content-Type","Idempotency-Key"])
app.include_router(health.router, prefix="/api", tags=["health"])
app.include_router(investigations.router, prefix="/api/investigations", tags=["investigations"])
app.include_router(approvals.router, prefix="/api/investigations", tags=["approvals"])
app.include_router(history.router, prefix="/api", tags=["history"])
app.include_router(websocket_router)

@app.get("/")
async def root(): return {"service":"DevOps Autopilot API", "health":"/api/health"}
