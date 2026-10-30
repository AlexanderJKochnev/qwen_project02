# app.core.utils.logger_decorators.py
"""
декораторы для логирования
"""

import asyncio
import time
from functools import wraps
from typing import AsyncIterator, Optional, Callable, Any
from loguru import logger


def log_progress(
    *,
    every_percent: int = 5,
    unit: str = "зап",
    sleep_between: float = 0.0,
):
    """
    Декоратор для async-генераторов.

    Элемент, который yield-ит генератор, трактуется как «вес» шага:
      - int  → прибавляется к счётчику (прогресс в записях/байтах/...)
      - иное → считается за 1

    total передаётся снаружи как keyword-only аргумент декоратора:
        async for _ in gen(..., total=N): ...
    Если total неизвестен (None/0) — логируется просто накопленный счётчик.
    генератор должен yield длину итератора
    """

    def decorator(func: Callable[..., AsyncIterator[Any]]):
        @wraps(func)
        async def wrapper(*args, total: Optional[int] = None, **kwargs):
            gen = func(*args, **kwargs)

            if total is None:
                for a in args:
                    if hasattr(a, "__len__"):
                        total = len(a)
                        break

            start = time.perf_counter()
            count = 0
            next_log = every_percent

            try:
                async for item in gen:
                    count += item if isinstance(item, int) else 1

                    if total:
                        if count * 100 / total >= next_log:
                            _log(total, count, start, unit)
                            next_log += every_percent
                    elif count % 1000 == 0:
                        _log(None, count, start, unit)

                    if sleep_between:
                        await asyncio.sleep(sleep_between)

                    yield item
            finally:
                elapsed = time.perf_counter() - start
                speed = count / elapsed if elapsed else 0
                tail = f"/{total}" if total else ""
                logger.success(
                    f"✅ Готово: {count}{tail} {unit} за {elapsed:.1f}с "
                    f"({speed:.0f} {unit}/сек)"
                )

        return wrapper

    return decorator


def _log(total: Optional[int], count: int, start: float, unit: str) -> None:
    elapsed = time.perf_counter() - start
    speed = count / elapsed if elapsed else 0.0
    if total:
        logger.info(
            f"📈 {count * 100 / total:.1f}% ({count}/{total}) — {speed:.0f} {unit}/сек"
        )
    else:
        logger.info(f"📈 {count} {unit} — {speed:.2f} {unit}/сек")


"""
объявление
    @classmethod
    @log_progress(every_percent=5, unit="зап", sleep_between=0.01)
    async def _process_pairs_(
        cls,
        ...
    ):
    ...
        for i in range(0, len(pairs), cls.chunk_size):
            ...
            chunk_updates = cls._process_chunk_(chunk, drinks, skip_keys)

            if not chunk_updates:
                continue
            ...
            yield len(chunk_updates)


logger.info(f"📊 Найдено {len(pairs)} записей для обработки")
        # Обрабатываем с прогресс-баром
        updated_count = 0
        async for weight in cls._process_pairs_(
            # request,
            session,
            pairs,
            skip_keys,
            ch_repo,
            drink_model,
            item_model,
            search_repo,
            drink_repository,
            item_repository,
            total=len(pairs),
        ):
            updated_count += weight
"""
