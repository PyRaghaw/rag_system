"""
One-off async script to create the pgvector extension, tables, and indexes.

Run with:  python -m scripts.init_db
"""
import asyncio

from app.logging_config import logger
from db.session import engine, ensure_database_schema


async def init_models() -> None:
    await ensure_database_schema()
    await engine.dispose()
    logger.info("Database schema ready (pgvector extension + tables + indexes).")


if __name__ == "__main__":
    asyncio.run(init_models())
