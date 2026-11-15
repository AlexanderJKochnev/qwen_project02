# app.core.config.sparse_client.py
from loguru import logger
import httpx

import asyncio
from typing import Iterable


from app.core.config.project_config import settings
from app.core.utils.embedding_tokenizer import clean_for_xlm_roberta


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


# ---- all above for testing only -----


class SparseClient:
    """
    Единый клиент для sparse-embedder с ленивой инициализацией.

    - Ленивая инициализация httpx.AsyncClient и семафора.
    - Нарезка длинных текстов на чанки с перекрытием.
    - Max-pooling весов для объединения чанков в один вектор документа.
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout: float | None = None,
        concurrency: int = 2,
        chunk_size: int = 400,
        chunk_overlap: int = 50,
        replace_umlauts: bool = True,
    ) -> None:
        self._base_url = base_url or settings.sparse_embedder_url
        self._timeout = timeout or settings.sparse_embedder_timeout
        self._concurrency = concurrency
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap
        self.replace_umlauts = replace_umlauts
        self._client: httpx.AsyncClient | None = None
        self._semaphore: asyncio.Semaphore | None = None
        self._init_lock = asyncio.Lock()

    # ---------- Ленивая инициализация ----------

    async def _ensure_client(self) -> tuple[httpx.AsyncClient, asyncio.Semaphore]:
        if self._client is not None and self._semaphore is not None:
            return self._client, self._semaphore
        async with self._init_lock:
            if self._client is None:
                self._client = httpx.AsyncClient(timeout=self._timeout)
            if self._semaphore is None:
                self._semaphore = asyncio.Semaphore(self._concurrency)
            return self._client, self._semaphore

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            self._semaphore = None

    # ---------- Низкоуровневый вызов ----------

    async def _embed_batch(
        self, texts: list[str], type_: str
    ) -> list[dict[str, float]]:
        client, semaphore = await self._ensure_client()
        async with semaphore:
            try:
                r = await client.post(
                    f"{self._base_url}/embed",
                    json={"texts": texts, "type": type_},
                )
                r.raise_for_status()
            except httpx.HTTPError as e:
                logger.exception("sparse-embedder batch failed")
                raise SparseEmbedderError(str(e)) from e
            return r.json()["embeddings"]

    # ---------- Нарезка и агрегация ----------

    def _chunk_text(self, text: str) -> list[str]:
        """
        Нарезает текст на куски по словам с перекрытием.

        Приблизительная оценка: 1 слово ≈ 1.3 токена для XLM-R.
        Если chunk_size=400 слов, это ≈ 520 токенов, что близко к лимиту.
        Для точности лучше использовать токенизатор модели, но для
        старта достаточно слов.
        """
        words = text.split()
        if not words:
            return []
        if len(words) <= self._chunk_size:
            return [text]

        chunks: list[str] = []
        step = self._chunk_size - self._chunk_overlap
        for i in range(0, len(words), step):
            chunk = " ".join(words[i : i + self._chunk_size])
            if chunk:
                chunks.append(chunk)
            if i + self._chunk_size >= len(words):
                break
        return chunks

    @staticmethod
    def _max_pool(vectors: list[dict[str, float]]) -> dict[str, float]:
        """Объединяет несколько sparse-векторов через max-pooling."""
        merged: dict[str, float] = {}
        for vec in vectors:
            for token, weight in vec.items():
                if weight > merged.get(token, 0.0):
                    merged[token] = weight
        return merged

    async def _embed_long_text(self, text: str) -> dict[str, float]:
        """Кодирует один длинный текст с нарезкой и max-pooling."""
        chunks = self._chunk_text(text)
        if not chunks:
            return {}
        if len(chunks) == 1:
            return (await self._embed_batch(chunks, "document"))[0]
        embeddings = await self._embed_batch(chunks, "document")
        return self._max_pool(embeddings)

    # ---------- Публичные методы ----------

    async def embed_documents(self, texts: list[str]) -> list[dict[str, float]]:
        """
        Кодирует документы. Для длинных текстов — нарезка + max-pooling.
        Возвращает список sparse-векторов в исходном порядке.
        """
        if not texts:
            return []
        # Разделяем: короткие кодируем батчем, длинные — по одному
        results: list[dict[str, float] | None] = [None] * len(texts)
        short_indices: list[int] = []
        for i, text in enumerate(texts):
            if len(text.split()) <= self._chunk_size:
                short_indices.append(i)
        # Короткие — батчем
        if short_indices:
            short_texts = [texts[i] for i in short_indices]
            short_embeddings = await self._embed_batch(short_texts, "document")
            for idx, emb in zip(short_indices, short_embeddings):
                results[idx] = {tok: float(w) for tok, w in emb.items()}
        # Длинные — по одному с нарезкой
        for i, text in enumerate(texts):
            if results[i] is None:
                results[i] = await self._embed_long_text(text)
        return results  # type: ignore[return-value]

    async def embed_query(self, text: str) -> dict[str, float]:
        """
        Кодирует запрос. Запросы обычно короткие — без нарезки.
        Если запрос длиннее chunk_size, применяем нарезку + max-pooling.
        """
        text = clean_for_xlm_roberta(text, self.replace_umlauts)
        if not text.strip():
            return {}
        if len(text.split()) <= self._chunk_size:
            return (await self._embed_batch([text], "query"))[0]
        chunks = self._chunk_text(text)
        embeddings = await self._embed_batch(chunks, "query")
        return self._max_pool(embeddings)

    async def embed_pairs(
        self,
        pairs: Iterable[tuple[int, str | None]],
        *,
        embed_chunk_size: int = 16,
    ) -> list[tuple[int, dict[str, float] | None]]:
        """
        Пакетная обработка (id, text) для заполнения БД.

        Возвращает (id, embedding | None) в исходном порядке.
        None — если текст пустой или чанк упал.
        Для кодировки запроса для по иска по этим данным использовать embed_query
        """
        pairs = list(pairs)
        if not pairs:
            return []
        replace_umlauts = self.replace_umlauts
        result: list[tuple[int, dict[str, float] | None]] = []
        valid: list[tuple[int, str]] = []
        for id_, text in pairs:
            if text is None or not text.strip():
                result.append((id_, None))
            else:
                valid.append((id_, text))

        # Кодируем пачками
        for i in range(0, len(valid), embed_chunk_size):
            batch = valid[i : i + embed_chunk_size]
            batch_ids = [id_ for id_, _ in batch]
            batch_texts = [
                clean_for_xlm_roberta(text, replace_umlauts) for _, text in batch
            ]

            try:
                embeddings = await self.embed_documents(batch_texts)
            except SparseEmbedderError:
                logger.error("Чанк %d–%d не обработан", i, i + len(batch))
                result.extend((id_, None) for id_ in batch_ids)
                continue

            for id_, emb in zip(batch_ids, embeddings):
                result.append((id_, emb))

        # Восстанавливаем исходный порядок
        order = {id_: idx for idx, (id_, _) in enumerate(pairs)}
        result.sort(key=lambda x: order[x[0]])
        return result


# Глобальный экземпляр для удобства (ленивая инициализация внутри)
sparse_client = SparseClient()
