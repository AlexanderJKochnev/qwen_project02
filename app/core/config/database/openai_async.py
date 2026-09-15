import asyncio
from openai import AsyncOpenAI


class OpenAIProvider:

    def __init__(self) -> None:
        self._client: AsyncOpenAI | None = None
        self._lock = asyncio.Lock()

    async def get_client(self) -> AsyncOpenAI:
        """Возвращает существующий клиент или лениво создает новый (thread-safe)."""
        if self._client is None:
            async with self._lock:
                # Повторная проверка внутри лока (Double-checked locking)
                if self._client is None:
                    # Конфигурируйте параметры (api_key, base_url и т.д.) здесь
                    # или передавайте их через переменные окружения автоматически
                    self._client = AsyncOpenAI(
                        base_url=self.config.get(
                            "base_url", "http://vllm-node:8000/v1/"
                        ),
                        api_key="token-not-needed",
                        http_client=self.http_client,
                        max_retries=0,
                    )
        return self._client

    async def close(self) -> None:
        """Очищает ресурсы при остановке приложения."""
        if self._client is not None:
            async with self._lock:
                if self._client is not None:
                    await self._client.close()
                    self._client = None


# Создаем единственный экземпляр провайдера на уровне модуля
openai_provider = OpenAIProvider()
