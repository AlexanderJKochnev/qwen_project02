# app.core.repositories.laya_repository.py
from __future__ import annotations

from typing import Any

import httpx

from app.core.config.database.laya_async import laya_provider


class LayaRepository:
    """
    Транспортный слой для llama.cpp /v1/systemone.
    Ничего не знает про переводы — просто отправляет state+questions.
    """

    @classmethod
    async def systemone(
        cls,
        state: dict[str, Any] | str,
        questions: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        client: httpx.AsyncClient = await laya_provider.get_client()

        resp = await client.post(
            "/v1/systemone",
            json={"state": state, "questions": questions},
        )
        resp.raise_for_status()  # 4xx/5xx → исключение, ловит service/router
        return resp.json()


# синглтон репозитория
laya_repository = LayaRepository()
