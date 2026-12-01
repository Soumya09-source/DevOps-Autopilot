"""Configuration loaded from the environment; no secrets are stored in source."""
from dataclasses import dataclass
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).with_name(".env"), override=False)
except ImportError:
    pass

@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    max_attempts: int = 3
    history_path: str = os.getenv("AGENT_HISTORY_PATH", "storage/history.json")
    use_langgraph: bool = os.getenv("USE_LANGGRAPH", "true").lower() == "true"
    auto_pull_images: bool = os.getenv("DEVOPS_AGENT_AUTO_PULL_IMAGES", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

settings = Settings()
