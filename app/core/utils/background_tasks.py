# app.core.utils.background_tasks.py
"""
вызов функции с декораторами

    @classmethod
    @background_unique
    @with_async_session
    async def item_search_content_sync_background(
        cls,
        request: Request,
        *,  # <--- ВСЕ аргументы ниже можно передать ТОЛЬКО по имени (как kwargs)
        session,  # Сюда декоратор запишет готовую сессию
        start_model,
        start_id: int,
        path_str: str,
        skip_keys: set,
    ):

    await YourClass.item_search_content_sync_background(
        request=request,  # Можно позиционно, но лучше по имени
        background_tasks=background_tasks,  # Перехватит @background_unique
        session_factory=db_helper.async_session_factory,  # Перехватит @with_async_session и добавит session
        start_model="SomeModel",
        start_id=123,
        path_str="/path",
        skip_keys=set(),
    )
"""

import asyncio
from functools import wraps
from typing import Callable
from loguru import logger

from app.core.config.database.db_async import DatabaseManager

# Глобальный словарь блокировок
_locks: dict[str, asyncio.Lock] = {}


def background(func: Callable) -> Callable:
    """Декоратор для асинхронных методов, которые должны выполняться только в фоне
    @backround
    @classmethod
    def ...
    как вызвать из роутера
    async def process(background_tasks: BackgroundTasks):
         return await UserService.process_users(**kwargs,background_tasks=background_tasks)
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        # Извлекаем background_tasks (он обязательно должен быть в kwargs)
        background_tasks = kwargs.pop("background_tasks")

        background_tasks.add_task(func, *args, **kwargs)
        logger.success(f"function {func.__name__} added to background tasks")
        # в самом методе добавить в конце
        # logger.success('фоновая задача завершена')
        return {"status": "queued", "task": func.__name__}

    return wrapper


def background_unique(func: Callable) -> Callable:
    """Декоратор: одновременно выполняется только одна задача с таким именем"""

    @wraps(func)
    async def wrapper(*args, **kwargs):
        background_tasks = kwargs.pop("background_tasks")
        lock = _locks.setdefault(func.__name__, asyncio.Lock())
        logger.warning(func.__name__)

        async def task_with_lock():
            async with lock:
                logger.info(f"Запуск {func.__name__}")
                await func(*args, **kwargs)
                logger.info(f"Завершен {func.__name__}")

        background_tasks.add_task(task_with_lock)
        logger.success(f"{func.__name__} добавлен в очередь")
        return {"status": "queued", "task": func.__name__}

    return wrapper


def with_async_session(func: Callable) -> Callable:
    """
    Декоратор для автоматического управления асинхронной сессией БД.
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        # Извлекаем фабрику сессий из аргументов
        # session_factory = kwargs.pop("session_factory", None)
        session_factory = DatabaseManager.session_maker
        if not session_factory:
            raise ValueError(
                "session_factory обязателен для декоратора @with_async_session"
            )

        # Открываем сессию непосредственно перед выполнением функции
        async with session_factory() as session:
            try:
                # Передаем сессию внутрь функции вместо фабрики
                kwargs["session"] = session
                result = await func(*args, **kwargs)
                await session.commit()
                return result
            except Exception as e:
                await session.rollback()
                logger.error(f"Ошибка в транзакции {func.__name__}: {e}")
                raise

    return wrapper
