"""Embeddings access layer.

Supports:
1. Google Gemini text-embedding-004 (768 dimensions)
2. HuggingFace / SentenceTransformers (if configured)
3. Deterministic semantic hashing fallback for offline/test mode
"""
import asyncio
import hashlib
import math
import os
import time
from typing import Any, List, Optional

import httpx

from app.config import settings
from app.logging_config import logger

try:
    from google import genai
except ImportError:
    genai = None

_RETRYABLE_STATUS = {429, 502, 503, 504}
_GEMINI_COOLDOWN_SECONDS = 60.0
_gemini_cooldown_until: float = 0.0


def _deterministic_pseudo_embedding(text: str, dim: int = 768) -> List[float]:
    """Deterministic normalized pseudo-embedding for offline/test mode when API keys are absent."""
    words = text.lower().split()
    vector = [0.0] * dim
    for w in words:
        h = int(hashlib.md5(w.encode("utf-8")).hexdigest(), 16)
        for i in range(4):
            idx = (h >> (i * 8)) % dim
            vector[idx] += 1.0

    for i in range(len(text) - 2):
        trigram = text[i : i + 3].lower()
        h = int(hashlib.sha256(trigram.encode("utf-8")).hexdigest(), 16) % dim
        vector[h] += 0.5

    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / norm for x in vector]


async def _embed_openrouter(texts: List[str]) -> Optional[List[List[float]]]:
    """Fetch embeddings from OpenRouter using OpenAI text-embedding-3-small with retries."""
    if not texts:
        return []
    openrouter_key = (
        getattr(settings, "openrouter_api_key", "") or os.getenv("OPENROUTER_API_KEY", "")
    ).strip()
    if not openrouter_key or not openrouter_key.startswith("sk-or-"):
        return None

    url = "https://openrouter.ai/api/v1/embeddings"
    headers = {
        "Authorization": f"Bearer {openrouter_key}",
        "Content-Type": "application/json",
    }
    dim = getattr(settings, "embedding_dim", 768)
    results: List[List[float]] = []
    batch_size = 32

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            for i in range(0, len(texts), batch_size):
                chunk = texts[i : i + batch_size]
                payload = {
                    "model": "openai/text-embedding-3-small",
                    "input": chunk if len(chunk) > 1 else chunk[0],
                    "dimensions": dim,
                }
                res = None
                for attempt in range(3):
                    res = await client.post(url, headers=headers, json=payload)
                    if res.status_code == 200 or res.status_code not in _RETRYABLE_STATUS:
                        break
                    await asyncio.sleep(0.5 * (2**attempt))

                if res is not None and res.status_code == 200:
                    data = res.json()
                    embs = [item["embedding"] for item in data["data"]]
                    results.extend(embs)
                else:
                    status = res.status_code if res is not None else "N/A"
                    body = res.text[:120] if res is not None else ""
                    logger.warning(f"OpenRouter embedding returned status {status}: {body}")
                    return None
        return results
    except Exception as exc:
        logger.warning(f"OpenRouter embedding API error: {exc}")
        return None


async def _embed_gemini(texts: List[str]) -> Optional[List[List[float]]]:
    """Fetch embeddings from Google Gemini without blocking the async event loop."""
    global _gemini_cooldown_until
    if not texts or genai is None:
        return None
    if time.monotonic() < _gemini_cooldown_until:
        return None

    gemini_key = (settings.gemini_api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not gemini_key or not gemini_key.startswith("AIzaSy"):
        return None

    def _call() -> List[List[float]]:
        client = genai.Client(api_key=gemini_key)
        contents: Any = texts[0] if len(texts) == 1 else texts
        result = client.models.embed_content(
            model=settings.embedding_model,
            contents=contents,
        )
        if len(texts) == 1 and getattr(result, "embedding", None) is not None:
            return [list(result.embedding.values)]
        return [list(e.values) for e in result.embeddings]

    try:
        return await asyncio.to_thread(_call)
    except Exception as exc:
        _gemini_cooldown_until = time.monotonic() + _GEMINI_COOLDOWN_SECONDS
        logger.warning(
            f"Gemini embedding call failed ({exc}). Cooling down Gemini embeddings for {_GEMINI_COOLDOWN_SECONDS:.0f}s."
        )
        return None


def _provider_order() -> List[str]:
    pref = (settings.embedding_provider or "openrouter").strip().lower()
    if pref == "gemini":
        return ["gemini", "openrouter"]
    return ["openrouter", "gemini"]


async def _embed_batch(texts: List[str]) -> List[List[float]]:
    if not texts:
        return []
    for provider in _provider_order():
        res = await (_embed_gemini(texts) if provider == "gemini" else _embed_openrouter(texts))
        if res is not None and len(res) == len(texts):
            return res

    if settings.strict_embeddings:
        raise RuntimeError(
            "All configured embedding providers failed and STRICT_EMBEDDINGS=true."
        )

    logger.warning(
        "All semantic embedding providers unavailable; falling back to deterministic pseudo-embeddings."
    )
    return [_deterministic_pseudo_embedding(t, dim=settings.embedding_dim) for t in texts]


async def embed_query(text: str) -> List[float]:
    """Embed single query string asynchronously."""
    return (await _embed_batch([text]))[0]


async def embed_documents(texts: List[str]) -> List[List[float]]:
    """Embed multiple document chunks asynchronously."""
    return await _embed_batch(texts)
