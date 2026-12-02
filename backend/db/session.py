"""Async SQLAlchemy engine / session factory and schema/index bootstrap."""
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.logging_config import logger

_USE_NULL_POOL = bool(
    os.getenv("VERCEL")
    or os.getenv("AWS_LAMBDA_FUNCTION_NAME")
    or os.getenv("PYTEST_CURRENT_TEST")
)

_engine_kwargs: dict = {
    "pool_pre_ping": True,
    "future": True,
}
if _USE_NULL_POOL:
    _engine_kwargs["poolclass"] = NullPool
else:
    _engine_kwargs["pool_size"] = 10
    _engine_kwargs["max_overflow"] = 20
    _engine_kwargs["pool_recycle"] = 1800

engine = create_async_engine(settings.database_url, **_engine_kwargs)

AsyncSessionLocal = async_sessionmaker(
    bind=engine, expire_on_commit=False, class_=AsyncSession
)


@asynccontextmanager
async def get_session() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def ensure_database_schema() -> None:
    """Create pgvector extension, ORM tables, HNSW vector index, and GIN FTS index."""
    from db.models import Base

    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))
        await conn.run_sync(Base.metadata.create_all)

        # Ensure HNSW cosine index for fast vector similarity search
        try:
            await conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_documents_embedding_hnsw "
                    "ON documents USING hnsw (embedding vector_cosine_ops);"
                )
            )
        except Exception as exc:
            logger.debug(f"HNSW index creation skipped/notice: {exc}")

        # Ensure GIN full-text search index for fast hybrid keyword retrieval
        try:
            await conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_documents_content_fts "
                    "ON documents USING gin (to_tsvector('english', content));"
                )
            )
        except Exception as exc:
            logger.debug(f"GIN FTS index creation skipped/notice: {exc}")
