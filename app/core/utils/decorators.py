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

            execution_time_ms = elapsed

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
                response["execution_time_second"] = round(execution_time_ms, 4)
                response["tokens_per_second"] = round(tokens_per_second, 2)

            return response

        return wrapper

    return decorator


def analyse_vllm_performance(
    tokens_field: str = "completion_tokens",
) -> Callable:
    """
    Декоратор для async-методов, возвращающих ChatCompletion (dict или pydantic).
    Возвращает (content, finish_reason) + метрики.

    Если извлечь content/finish_reason не удалось — возвращает response целиком.
    """

    def _get(obj, key, default=None):
        """Универсальный доступ: и к dict, и к pydantic-объекту."""
        try:
            return obj[key]
        except:
            return default

    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        async def wrapper(*args, **kwargs) -> Any:
            start = time.perf_counter()
            response = await func(*args, **kwargs)
            elapsed = time.perf_counter() - start

            execution_time_sec = round(elapsed, 4)

            # --- метрики ---
            usage = _get(response, "usage")
            tokens = _get(usage, tokens_field) if usage is not None else None
            tokens_per_second = (
                round(tokens / elapsed, 2) if (tokens and elapsed > 0) else None
            )
            id = _get(response, "id")

            # --- извлекаем content / finish_reason ---
            choices = _get(response, "choices")
            if not choices:
                return response

            try:
                first = choices[0]
                message = _get(first, "message")
                content = _get(message, "content")
                finish_reason = _get(first, "finish_reason")
            except (AttributeError, IndexError, TypeError, KeyError):
                return response

            if content is None:
                return response

            content = content.strip()

            # --- метрики в ответ (если это dict — просто, если объект — через setattr) ---
            if isinstance(response, dict):
                response["execution_time_sec"] = execution_time_sec
                response["tokens_per_second"] = tokens_per_second
            else:
                try:
                    response.execution_time_sec = execution_time_sec
                    response.tokens_per_second = tokens_per_second
                except Exception:
                    pass
            if finish_reason == "stop":
                logger.info(
                    f"{finish_reason=}, {execution_time_sec=}, {tokens_per_second=}, {id=}, content"
                )

                return {"content": content}
            else:
                logger.error(
                    f"{finish_reason=}, {execution_time_sec=}, {tokens_per_second=}, response"
                )
                return response

        return wrapper

    return decorator
