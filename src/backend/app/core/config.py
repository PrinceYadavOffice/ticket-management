"""Application configuration."""

from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repository root: src/backend/app/core/config.py → parents[4]
_REPO_ROOT = Path(__file__).resolve().parents[4]
_ENV_FILE = _REPO_ROOT / ".env"
_DATA_DIR = _REPO_ROOT / "data"
_DEFAULT_DB_PATH = _DATA_DIR / "tickets.db"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE) if _ENV_FILE.exists() else None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = f"sqlite:///{_DEFAULT_DB_PATH}"
    cors_origins: str = "http://localhost:5173"

    # --- AI assistant (C2) ---
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_embedding_model: str = "gemini-embedding-001"
    kb_dir: str = str(_DATA_DIR / "support_assistant_rag_knowledge_base")
    chroma_dir: str = str(_DATA_DIR / "chroma")
    rag_top_k: int = 4
    rag_min_score: float = 0.62  # measured: relevant top hits 0.67-0.76, unrelated 0.50-0.59
    mcp_timeout_seconds: float = 20.0

    @field_validator("database_url")
    @classmethod
    def _relative_sqlite_from_repo_root(cls, value: str) -> str:
        """`sqlite:///./data/tickets.db` means "from the repository root", whatever
        folder the server (or the MCP subprocess) was started in."""
        prefix = "sqlite:///./"
        if value.startswith(prefix):
            return f"sqlite:///{_REPO_ROOT / value[len(prefix):]}"
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    def ensure_data_dir(self) -> None:
        _DATA_DIR.mkdir(parents=True, exist_ok=True)


settings = Settings()
settings.ensure_data_dir()
