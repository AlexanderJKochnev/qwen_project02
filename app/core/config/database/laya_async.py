# app.core.config.database.laya_async.py
from __future__ import annotations

import asyncio
from typing import Any

import httpx


class LayaProvider:
    """
    Провайдер для llama.cpp /v1/systemone (decision-модели: Laya, Jev, Kev и т.п.).

    В отличие от OpenAI-совместимых API, /v1/systemone принимает:
        {
          "state": {...} | "строка",
          "questions": {
             "<key>": {"type": "noul" | "choice" | "score",
                       "instructions": "...",
                       "criteria": ... }   # для choice/score
          }
        }
    и возвращает {"answers": {<key>: {...}}, "usage": {...}}.

    Эндпоинт НЕ поддерживает стриминг и НЕ является OpenAI-совместимым,
    поэтому AsyncOpenAI здесь не используется — только httpx.
    """

    def __init__(
        self,
        base_url: str = "http://laya-cpu-server:8080",
        timeout: float = 60.0,
        connect_timeout: float = 10.0,
    ) -> None:
        # base_url без /v1 — эндпоинт /v1/systemone добавляется в методе
        self._base_url = base_url.rstrip("/")
        self._timeout = httpx.Timeout(timeout, connect=connect_timeout)
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()

    async def get_client(self) -> httpx.AsyncClient:
        """Ленивая, потокобезопасная инициализация HTTP-клиента."""
        if self._client is None:
            async with self._lock:
                if self._client is None:
                    self._client = httpx.AsyncClient(
                        base_url=self._base_url,
                        limits=httpx.Limits(
                            max_keepalive_connections=20,
                            max_connections=100,
                            keepalive_expiry=30.0,
                        ),
                        timeout=self._timeout,
                        headers={"Content-Type": "application/json"},
                    )
        return self._client

    async def systemone(
        self,
        state: dict[str, Any] | str,
        questions: dict[str, dict[str, Any]],
        *,
        raise_on_error: bool = True,
    ) -> dict[str, Any]:
        """
        Один вызов /v1/systemone.

        :param state:     произвольный JSON-объект или строка (текст/документ).
        :param questions: словарь вопросов в формате llama.cpp.
        :param raise_on_error: если True — бросает httpx.HTTPStatusError
                               при не-2xx; если False — возвращает {"error": ...}.
        :return: сырой JSON-ответ сервера (dict).
        """
        client = await self.get_client()
        payload = {"state": state, "questions": questions}

        resp = await client.post("/v1/systemone", json=payload)

        if raise_on_error:
            resp.raise_for_status()
        elif resp.is_error:
            return {
                "error": True,
                "status_code": resp.status_code,
                "body": resp.text,
            }

        return resp.json()

    async def close(self) -> None:
        """Цивилизованно закрываем пулы при остановке FastAPI."""
        async with self._lock:
            if self._client is not None:
                await self._client.aclose()
                self._client = None


# Единственный инстанс провайдера
laya_provider = LayaProvider()
