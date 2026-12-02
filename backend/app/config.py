"""Centralized application settings, loaded once from environment / .env.

Enforces strict document-only configuration for enterprise RAG assistant.
"""
import json
import os
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any, List

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def sanitize_filename(filename: str) -> str:
    """Return a safe basename, rejecting empty, hidden-traversal, or path-escaping names."""
    if not filename or "\x00" in filename:
        raise ValueError("Invalid filename.")
    cleaned = filename.replace("\\", "/").strip()
    base = Path(cleaned).name.strip()
    if not base or base in {".", ".."} or "/" in base or "\\" in base:
        raise ValueError(f"Invalid filename: {filename!r}")
    return base


def get_upload_dir() -> Path:
    """Single source of truth for uploaded source document storage."""
    if os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        d = Path(tempfile.gettempdir()) / "rag_data" / "uploaded_documents"
    else:
        d = Path(__file__).resolve().parent / "data" / "uploaded_documents"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_image_dir() -> Path:
    """Single source of truth for extracted document image storage."""
    if os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        d = Path(tempfile.gettempdir()) / "rag_data" / "extracted_images"
    else:
        d = Path(__file__).resolve().parent.parent / "data" / "extracted_images"
    d.mkdir(parents=True, exist_ok=True)
    return d


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parent.parent / ".env"),
        extra="ignore",
    )

    # Environment
    environment: str = "development"

    # Gemini LLM & Embeddings (Primary)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-1.5-flash"
    embedding_model: str = "text-embedding-004"
    embedding_dim: int = 768

    # OpenRouter LLM (Strict Document Rephrasing)
    openrouter_api_key: str = ""
    openrouter_model: str = "meta-llama/llama-3.3-70b-instruct"

    # Alternative LLM Provider (Groq)
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"

    # Provider Selection
    llm_provider: str = "openrouter"
    embedding_provider: str = "gemini"
    strict_embeddings: bool = False

    # Hard Relevance Gate & RAG Parameters (Configurable via SIMILARITY_THRESHOLD)
    similarity_threshold: float = 0.35
    top_k: int = 4

    # Strict Document-Only Enterprise Flags
    web_search_enabled: bool = False
    mcp_tools_enabled: bool = False
    general_knowledge_enabled: bool = False

    # Upload & Security Controls
    max_upload_size_mb: int = 50
    cors_origins: str = (
        "http://localhost:5173,http://127.0.0.1:5173,"
        "http://localhost:3000,http://127.0.0.1:3000"
    )

    # Database
    database_url: str = ""

    # App
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"
    max_verification_retries: int = 1

    # Streamlit / Web UI
    backend_url: str = "http://localhost:8000"

    @property
    def cors_origins_list(self) -> List[str]:
        raw = (self.cors_origins or "").strip()
        if not raw:
            return []
        if raw.startswith("["):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(o).strip().strip('"').strip("'") for o in parsed if str(o).strip()]
            except json.JSONDecodeError:
                pass
        return [o.strip().strip('"').strip("'") for o in raw.split(",") if o.strip()]

    @property
    def max_upload_bytes(self) -> int:
        return max(1, self.max_upload_size_mb) * 1024 * 1024

    @field_validator("database_url", mode="before")
    @classmethod
    def _force_async_driver(cls, v: Any) -> str:
        url = str(v or "").strip()
        if not url:
            url = (
                os.getenv("DATABASE_URL")
                or os.getenv("POSTGRES_URL")
                or os.getenv("POSTGRES_URL_NON_POOLING")
                or os.getenv("POSTGRES_PRISMA_URL")
                or "postgresql+asyncpg://postgres:postgres@localhost:5432/copilot_db"
            )
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql+asyncpg://", 1)
        elif url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        elif url.startswith("postgresql+psycopg2://"):
            url = url.replace("postgresql+psycopg2://", "postgresql+asyncpg://", 1)
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
