import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    mode: str = "demo"
    base_url: str = "https://api.openai.com/v1"
    model: str = ""
    api_key: str = ""
    max_calls: int = 6
    team_max_calls: int = 18
    timeout: float = 45
    thinking: str = "disabled"
    max_output_tokens: int = 2048
    auth_required: bool = False
    staff_review_required: bool = False

    def __post_init__(self):
        if self.mode not in ("demo", "llm"):
            raise ValueError("AGENT_MODE must be demo or llm")
        if self.thinking not in ("disabled", "enabled", "auto"):
            raise ValueError("LLM_THINKING must be disabled, enabled or auto")

    @classmethod
    def from_env(cls):
        return cls(
            data_dir=Path(os.getenv("APP_DATA_DIR", "data")),
            mode=os.getenv("AGENT_MODE", "demo"),
            base_url=os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            model=os.getenv("LLM_MODEL", ""),
            api_key=os.getenv("LLM_API_KEY", ""),
            max_calls=max(1, min(12, int(os.getenv("LLM_MAX_CALLS", "6")))),
            team_max_calls=max(3, min(32, int(os.getenv("LLM_TEAM_MAX_CALLS", "18")))),
            timeout=float(os.getenv("LLM_TIMEOUT_SECONDS", "45")),
            thinking=os.getenv("LLM_THINKING", "disabled"),
            max_output_tokens=max(128, min(16384, int(os.getenv("LLM_MAX_OUTPUT_TOKENS", "2048")))),
            auth_required=os.getenv("AUTH_REQUIRED", "false").lower() == "true",
            staff_review_required=os.getenv("STAFF_REVIEW_REQUIRED", "false").lower() == "true",
        )
