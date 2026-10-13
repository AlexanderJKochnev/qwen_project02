# app.core.utils.decorators.py
import json
import time
import functools
from typing import Callable, Any

from loguru import logger


def measure_vllm_performance(
    tokens_field: str = "completion_tokens",
) -> Callable:
    """
    Декоратор для async-методов, возвращающих dict-ответ от vLLM/OpenAI-совместимого API.

    Добавляет в ответ на первом уровне:
      - execution_time_ms: время выполнения в миллисекундах
      - tokens_per_second: скорость генерации (токенов/сек)

    :param tokens_field: какое поле из usage использовать для расчёта скорости.
                         Обычно "completion_tokens" (токены, сгенерированные моделью)
                         или "total_tokens" (все токены запроса).
    применение:
    @classmethod
    @measure_vllm_performance(tokens_field="completion_tokens")
    """

    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        async def wrapper(*args, **kwargs) -> Any:
            start = time.perf_counter()
            response = await func(*args, **kwargs)
            elapsed = time.perf_counter() - start

            execution_time_ms = elapsed * 1000.0

            tokens = None
            if isinstance(response, dict):
                usage = response.get("usage") or {}
                tokens = usage.get(tokens_field)

            if tokens:
                # elapsed в секундах; защищаемся от деления на 0
                tokens_per_second = tokens / elapsed if elapsed > 0 else None
            else:
                tokens_per_second = None

            if isinstance(response, dict):
                response["execution_time_ms"] = round(execution_time_ms)
                response["tokens_per_second"] = round(tokens_per_second, 2)

            return response

        return wrapper

    return decorator


def analyse_vllm_performance(
    tokens_field: str = "completion_tokens",
) -> Callable:
    """
    Декоратор для async-методов, возвращающих ChatCompletion (объект OpenAI SDK).
    Возвращает кортеж (content, finish_reason) + добавляет метрики.

    На первом уровне в response проставляет:
      - execution_time_ms
      - tokens_per_second

    Если извлечь content/finish_reason не удалось — возвращает response целиком.
    """

    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        async def wrapper(*args, **kwargs) -> Any:
            start = time.perf_counter()
            response = await func(*args, **kwargs)
            elapsed = time.perf_counter() - start

            execution_time_ms = elapsed * 1000.0

            # --- метрики ---
            tokens = None
            try:
                usage = getattr(response, "usage", None)
                if usage is not None:
                    tokens = getattr(usage, tokens_field, None)
            except Exception:
                tokens = None

            tokens_per_second = (
                round(tokens / elapsed, 2)
                if (tokens and elapsed > 0)
                else None
            )

            # --- попытка извлечь content/finish_reason ---
            content: str | None = None
            finish_reason: str | None = None
            try:
                choice = response.choices[0]
                content = choice.message.content.strip()
                finish_reason = choice.finish_reason
            except (AttributeError, IndexError, TypeError):
                # нечего извлекать — отдаём как есть
                return response

            # --- метрики на первый уровень (если объект позволяет) ---
            try:
                setattr(response, "execution_time_ms", round(execution_time_ms))
                setattr(response, "tokens_per_second", tokens_per_second)
            except Exception:
                pass

            return content, finish_reason

        return wrapper

    return decorator