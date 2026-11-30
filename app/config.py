from dataclasses import dataclass
from pathlib import Path
import os

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "")
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
    llm_base_url: str = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1")
    ai_daily_limit: int = int(os.getenv("AI_DAILY_LIMIT", "20"))
    cookie_secure: bool = os.getenv("VERCEL") == "1" or os.getenv("COOKIE_SECURE", "false").lower() == "true"


settings = Settings()
