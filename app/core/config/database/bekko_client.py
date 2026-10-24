# app.core.config.database.bekko_client.py
"""
клиент для оценки качества перевода
"""

import httpx
from typing import Literal

BEKKO_URL = "http://bekko-embed:8200"  # имя сервиса в docker-compose

# ID моделей в Bun-сервисе (должны совпадать с тем, что лежит в /app/models/)
MODEL_IDS = {
    "8m": "hotchpotch/bekko-embedding-v1-a8m",
    "25m": "hotchpotch/bekko-embedding-v1-a25m",
}

ModelChoice = Literal["8m", "25m"]


async def score_pair(
    client: httpx.AsyncClient,
    source: str,
    translation: str,
    model: ModelChoice = "8m",
) -> float:
    """
    Отправляет пару (source, translation) в Bun-сервис.
    Возвращает cosine_similarity, округлённый до 4 знаков.
    """
    model_id = MODEL_IDS[model]
    resp = await client.post(
        f"{BEKKO_URL}/embed",
        json={
            "source": source,
            "translation": translation,
            "model": model_id,
        },
        timeout=60.0,  # первый запрос может грузить модель
    )
    resp.raise_for_status()
    data = resp.json()
    return round(float(data["cosine_similarity"]), 4)
