# app.core.config.sparse_client.py
from loguru import logger
import httpx

from app.core.config.project_config import settings


class SparseEmbedderError(RuntimeError):
    pass


async def _embed(texts: list[str], type_: str) -> list[dict[str, float]]:
    """Низкоуровневый асинхронный вызов /embed у sparse-embedder."""
    url = f"{settings.sparse_embedder_url}/embed"
    try:
        async with httpx.AsyncClient(
            timeout=settings.sparse_embedder_timeout
        ) as client:
            r = await client.post(url, json={"texts": texts, "type": type_})
            r.raise_for_status()
    except httpx.HTTPError as e:
        logger.exception("sparse-embedder недоступен: %s", e)
        raise SparseEmbedderError(str(e)) from e
    return r.json()["embeddings"]


async def embed_documents(texts: list[str]) -> list[dict[str, float]]:
    return await _embed(texts, "document")


async def embed_query(text: str) -> dict[str, float]:
    return (await _embed([text], "query"))[0]
