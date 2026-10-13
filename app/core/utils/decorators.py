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
                finish_reason = response.get("choices", [])[0].get("finish_reason")
                content = response.get("choices", [])[0].message.content.strip()

            if tokens:
                # elapsed в секундах; защищаемся от деления на 0
                tokens_per_second = tokens / elapsed if elapsed > 0 else None
            else:
                tokens_per_second = None
            content = content or ""

            execution_time_ms = round(execution_time_ms)
            tokens_per_second = round(tokens_per_second, 2)

            logger.info(f"{execution_time_ms=}, {tokens_per_second=}, {finish_reason=}")
            if finish_reason != "stop":
                logger.critical(f"vllm.error: {finish_reason=}")
                logger.info(f"{json.dumps(response, indent=4, ensure_ascii=False)}")

            return content  # response.choices[0].message.content.strip()

        return wrapper

    return decorator
