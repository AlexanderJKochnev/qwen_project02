import asyncio

import httpx
from openai import AsyncOpenAI

from app.core.config.project_config import settings


class OpenAIProvider:

    def __init__(self) -> None:
        self._client: AsyncOpenAI | None = None
        self._lock: asyncio.Lock | None = None
        # self._lock = asyncio.Lock()
        self._http_client: httpx.AsyncClient | None = None
        self.base_url = "http://vllm-node:8000/v1/"

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()  # создаётся в текущем loop
        return self._lock

    async def get_client(self) -> AsyncOpenAI:
        """Ленивая, потокобезопасная инициализация."""
        if self._client is None:
            async with self._get_lock():  # self._lock:
                if self._client is None:
                    # 1. Создаем правильный AsyncClient с адекватными пулами
                    self._http_client = httpx.AsyncClient(
                        limits=httpx.Limits(
                            max_keepalive_connections=None,  # == max_connection, попробовать если что вернуть 2
                            # max_keepalive_connections=20,  # Увеличили для стабильности
                            max_connections=100,  # Увеличили под нагрузку
                            keepalive_expiry=30.0,
                        ),
                        timeout=httpx.Timeout(300.0, connect=10.0),
                        # timeout=httpx.Timeout(60.0, connect=10.0),
                    )
                    # 2. Передаем его в AsyncOpenAI.
                    # Библиотека сама корректно подхватит его без ручных __aenter__
                    self._client = AsyncOpenAI(
                        base_url=self.base_url,
                        api_key="token-not-needed",
                        http_client=self._http_client,
                        max_retries=2,  # Даем 2 попытки на случай микро-сбоев сети
                    )
        return self._client

    async def close(self) -> None:
        """Цивилизованно закрываем пулы при остановке FastAPI."""
        async with self._get_lock():  # self._lock:
            # Важно: закрываем именно httpx.AsyncClient, так как мы создали его вручную
            if self._http_client is not None:
                await self._http_client.aclose()
                self._http_client = None
            self._client = None


# Единственный инстанс провайдера
openai_provider = OpenAIProvider()
