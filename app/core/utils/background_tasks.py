# app.core.utils.background_tasks.py
"""
декораторы
"""

import pickle

import asyncio
from functools import wraps
from typing import Any, Callable
from loguru import logger
from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import select
from sqlalchemy.orm import DeclarativeBase

from app.core.config.database.db_async import (
    db_manager,
    TrackedAsyncSession,
    db_manager,
)
from app.core.config.project_config import settings

# Глобальный словарь блокировок
_locks: dict[str, asyncio.Lock] = {}

# ----REDIS DECORATOR-----
_pool = None

WORKER_INJECTED = {"session", "openai_client", "app_state"}


async def get_pool():
    global _pool
    if _pool is None:
        _pool = await create_pool(
            RedisSettings(host="redis", port=6379, password=settings.REDIS_PWD)
        )
    return _pool


def redis_free_task(func=None, *, unique: bool = False, lock_timeout: int = 3600):
    """
    декоратор для отправки метода в задачу ARQ
    применение
    # запуск неуникальной задачи
    @redis_free_task
    async def ...

    # запуск уникальной задачи
    @redis_free_task(unique=True, lock_timeout=600)
    async def ...
    """

    def decorator(fn):
        module_path = fn.__module__
        attr_path = fn.__name__
        # Уникальное имя задачи на основе пути модуля и имени функции
        task_uid = f"{module_path}.{attr_path}"

        @wraps(fn)
        async def wrapper(*args, **kwargs):
            # 1. ВЕТКА ВОРКЕРА (непосредственное выполнение кода)
            if kwargs.pop("_run_now", False):
                if not unique:
                    return await fn(*args, **kwargs)

                # Если задача уникальная — захватываем распределенный лок в Redis
                pool = await get_pool()
                lock = pool.lock(
                    f"lock:{task_uid}", timeout=lock_timeout, blocking=False
                )

                if not await lock.acquire():
                    logger.info(
                        f"Уникальная задача {task_uid} уже выполняется. Пропускаем дубль."
                    )
                    return None

                try:
                    return await fn(*args, **kwargs)
                finally:
                    try:
                        if await lock.locked():
                            await lock.release()
                    except Exception as e:
                        logger.warning(
                            f"Ошибка при снятии блокировки для {task_uid}: {e}"
                        )

            # 2. ВЕТКА FASTAPI (постановка задачи в очередь ARQ)
            clean_kwargs = {k: v for k, v in kwargs.items() if k not in WORKER_INJECTED}
            pool = await get_pool()

            enqueue_kwargs = {}
            if unique:
                # Фиксированный _job_id не даст создать дубль в очереди, пока задача ждет или идет
                enqueue_kwargs["_job_id"] = f"unique_job:{task_uid}"

            job = await pool.enqueue_job(
                "background_func",
                module_path=module_path,
                attr_path=attr_path,
                args=list(args),
                kwargs=clean_kwargs,
                **enqueue_kwargs,
            )

            return {
                "job_id": job.job_id if job else None,
                "already_running": job is None and unique,
            }

        return wrapper

    # Поддержка вызова как без скобок (@redis_free_task), так и со скобками (@redis_free_task(unique=True))
    if func is not None:
        return decorator(func)
    return decorator


def redis_free_task1(func):
    """
    не используется - удалить после 01/12/2026
    """
    module_path = func.__module__
    attr_path = func.__name__

    @wraps(func)
    async def wrapper(*args, **kwargs):
        # Если вызов идет из воркера (фолбэк-проверка)
        if kwargs.pop("_run_now", False):
            return await func(*args, **kwargs)

        # Вызов из FastAPI — ставим в очередь
        clean_kwargs = {k: v for k, v in kwargs.items() if k not in WORKER_INJECTED}

        pool = await get_pool()
        job = await pool.enqueue_job(
            "background_func",
            module_path=module_path,
            attr_path=attr_path,
            args=list(args),
            kwargs=clean_kwargs,
        )
        # Возвращаем строго сериализуемый плоский словарь
        return {
            "job_id": job.job_id if job else None,
        }

    return wrapper


def redis_background_task(func):
    """запуск classmethod function in ARQ"""

    @wraps(func)
    async def wrapper(*args, **kwargs):
        # 1. Если вызов из воркера — просто выполняем оригинал
        if kwargs.pop("_run_now", False):
            return await func(*args, **kwargs)

        # 2. Вызов из основного приложения: определяем реальный класс (cls)
        if args and isinstance(args[0], type):
            # Случай @classmethod: args[0] — это актуальный дочерний класс в рантайме
            actual_cls = args[0]
            module_path = actual_cls.__module__
            # Собираем путь: имя дочернего класса + имя метода
            attr_path = f"{actual_cls.__name__}.{func.__name__}"
        else:
            # Фолбэк для обычных функций (если декоратор применится не к @classmethod)
            module_path = func.__module__
            attr_path = func.__qualname__

        logger.debug(f"Динамически определен класс задачи: {module_path}.{attr_path}")

        # Очищаем аргументы
        clean_args = args[1:] if args else ()
        clean_kwargs = {k: v for k, v in kwargs.items() if k not in WORKER_INJECTED}

        # Отправляем в ARQ
        pool = await get_pool()
        job = await pool.enqueue_job(
            "background_func",
            module_path=module_path,
            attr_path=attr_path,  # Передаем путь к ДОЧЕРНЕМУ классу (например, "ChildTranslateService.run_pg_vllm")
            args=list(clean_args),
            kwargs=clean_kwargs,
        )
        return {
            "status": "queued",
            "task": f"{module_path}.{attr_path}",
            "job_id": job.job_id if job else None,
        }

    return wrapper


async def _universal_id_streamer(
    session,
    model: type[DeclarativeBase],
    filters: dict[str, Any] | None = None,
    pk_col: str = "id",
    yield_per: int = 2000,
):
    """
    Универсальный асинхронный генератор для потокового чтения первичных ключей
    из любой модели SQLAlchemy по словарю фильтров без загрузки в RAM.
    """
    column = getattr(model, pk_col)
    stmt = select(column)

    if filters:
        for field_name, value in filters.items():
            col = getattr(model, field_name)
            if value is None:
                stmt = stmt.where(col.is_(None))
            elif isinstance(value, (list, tuple, set)):
                stmt = stmt.where(col.in_(value))
            else:
                stmt = stmt.where(col == value)

    stmt = stmt.order_by(column).execution_options(yield_per=yield_per)

    result = await session.stream_scalars(stmt)
    async for item_id in result:
        yield item_id


def redis_db_batch_task(
    func=None,
    *,
    batch_arg: str = "item_ids",
    default_batch_size: int = 100,
    pk_col: str = "id",
    redis_concurrency: int = 50,
):
    """
    Декоратор, превращающий метод обработки батча в распределенный пайплайн:
    - В FastAPI: принимает model и filters, потоково читает ID из БД и ставит батчи в ARQ.
    - В воркере ARQ (_run_now=True): выполняет логику над одним конкретным батчем.
    """

    def decorator(fn):
        module_path = fn.__module__
        attr_path = fn.__name__

        @wraps(fn)
        async def wrapper(*args, **kwargs):
            # =========================================================
            # 1. ВЕТКА ВОРКЕРА ARQ (обработка одного конкретного батча)
            # =========================================================
            if kwargs.pop("_run_now", False):
                # Очищаем служебные параметры диспетчеризации, если они вдруг остались
                kwargs.pop("model", None)
                kwargs.pop("filters", None)
                kwargs.pop("batch_size", None)
                return await fn(*args, **kwargs)

            # =========================================================
            # 2. ВЕТКА FASTAPI (потоковое чтение из БД -> нарезка -> ARQ)
            # =========================================================
            model = kwargs.pop("model", None)
            filters = kwargs.pop("filters", None)
            batch_size = kwargs.pop("batch_size", default_batch_size)
            session = kwargs.pop("session", None)

            if model is None:
                raise ValueError(
                    f"Для запуска батч-задачи '{attr_path}' необходимо передать аргумент model=..."
                )
            if session is None:
                raise ValueError(
                    f"Для запуска батч-задачи '{attr_path}' необходимо передать session=..."
                )

            # Остальные аргументы (например, tbl_name="item") прокинутся в каждый воркер
            shared_kwargs = {
                k: v for k, v in kwargs.items() if k not in WORKER_INJECTED
            }

            pool = await get_pool()
            semaphore = asyncio.Semaphore(redis_concurrency)
            pending_tasks: set[asyncio.Task] = set()
            total_jobs = 0

            async def _enqueue_chunk(chunk_list: list):
                async with semaphore:
                    call_kwargs = {**shared_kwargs, batch_arg: chunk_list}
                    await pool.enqueue_job(
                        "background_func",
                        module_path=module_path,
                        attr_path=attr_path,
                        args=[],
                        kwargs=call_kwargs,
                    )

            buffer = []
            async for item_id in _universal_id_streamer(
                session, model, filters, pk_col=pk_col
            ):
                buffer.append(item_id)
                if len(buffer) >= batch_size:
                    chunk_to_send = buffer[:batch_size]
                    buffer = buffer[batch_size:]

                    task = asyncio.create_task(_enqueue_chunk(chunk_to_send))
                    pending_tasks.add(task)
                    task.add_done_callback(pending_tasks.discard)
                    total_jobs += 1

                    if len(pending_tasks) >= redis_concurrency * 2:
                        await asyncio.wait(
                            pending_tasks, return_when=asyncio.FIRST_COMPLETED
                        )

            if buffer:
                task = asyncio.create_task(_enqueue_chunk(buffer))
                pending_tasks.add(task)
                total_jobs += 1

            if pending_tasks:
                await asyncio.gather(*pending_tasks)

            logger.info(f"[{attr_path}] Поставлено батчей в очередь: {total_jobs}")
            return {"jobs_count": total_jobs}

        return wrapper

    if func is not None:
        return decorator(func)
    return decorator


# ----END REDIS DECORATOR----------

# ----FAST API BACKGROUND TASKS----


def background(func: Callable) -> Callable:
    """Декоратор для асинхронных методов, которые должны выполняться только в фоне
    @classmethod
    @background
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
        # берем фабрику из-вне
        session_factory = db_manager.session_maker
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


def background_unique_with_async(func: Callable) -> Callable:
    """
    любую функцию у которой есть в аргументах session: TrackedAsyncSession
    запускает в background_tasks только один раз одновременно
    условия:
    1. в аргументах должен быть session: TrackedAsyncSession
    2. все аргументы должны передаваться как kwargs:
       session=session, id=id, ...
    actions:
    1. получает из session app.state и background_tasks
    2. регистрирует задачу в background_tasks
    3. проверяет что бы была уникальной
    4. запускает фабрику сессий.
    5. подменяет переданную в аргументах сессию на локальную из фабрики
    6. добавляет в аргумента app_state
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        # Извлекаем сессию из аргументов
        session: TrackedAsyncSession = kwargs.pop("session", None)
        if not session:
            raise ValueError(
                "session обязателен для декоратора @background_unique_with_async"
            )
        # берем фабрику из-вне
        session_factory = db_manager.session_maker
        # получаем background_tasks & app.state
        background_tasks = session._background_tasks
        app_state = session._app_state

        lock = _locks.setdefault(func.__name__, asyncio.Lock())
        logger.warning(func.__name__)

        async def task_with_lock():
            async with lock:
                logger.info(f"Запуск {func.__name__}")
                # Открываем сессию непосредственно перед выполнением функции
                async with session_factory() as session:
                    try:
                        # Передаем сессию внутрь функции вместо фабрики
                        kwargs["session"] = session
                        # kwargs["background_tasks"] = background_tasks
                        kwargs["app_state"] = app_state
                        await func(*args, **kwargs)
                        await session.commit()
                        logger.info(f"Завершен {func.__name__}")
                    except Exception as e:
                        await session.rollback()
                        logger.error(f"Ошибка в транзакции {func.__name__}: {e}")
                        raise

        background_tasks.add_task(task_with_lock)
        logger.success(f"{func.__name__} добавлен в очередь")
        return {"status": "queued", "task": func.__name__}

    return wrapper


def background_with_async(func: Callable) -> Callable:
    """
    любую функцию у которой есть в аргументах session: TrackedAsyncSession
    запускает в background_tasks сколько угодна раз одновременно!!!
    условия:
    1. в аргументах должен быть session: TrackedAsyncSession
    2. все аргументы должны передаваться как kwargs:
       session=session, id=id, ...
    actions:
    1. получает из session app.state и background_tasks
    2. регистрирует задачу в background_tasks
    3. проверяет что бы была уникальной
    4. запускает фабрику сессий.
    5. подменяет переданную в аргументах сессию на локальную из фабрики
    6. добавляет в аргумента app_state
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        # Извлекаем сессию из аргументов
        session: TrackedAsyncSession = kwargs.pop("session", None)
        if not session:
            raise ValueError(
                "session обязателен для декоратора @background_unique_with_async"
            )
        # берем фабрику из-вне
        session_factory = db_manager.session_maker
        # получаем background_tasks & app.state
        background_tasks = session._background_tasks
        app_state = session._app_state

        async def task_with_async():
            logger.info(f"Запуск {func.__name__}")
            # Открываем сессию непосредственно перед выполнением функции
            async with session_factory() as session:
                try:
                    # Передаем сессию внутрь функции вместо фабрики
                    kwargs["session"] = session
                    # kwargs["background_tasks"] = background_tasks
                    kwargs["app_state"] = app_state
                    result = await func(*args, **kwargs)
                    await session.commit()
                    return result
                except Exception as e:
                    await session.rollback()
                    logger.error(f"Ошибка в транзакции {func.__name__}: {e}")
                    raise
            logger.info(f"Завершен {func.__name__}")

        background_tasks.add_task(task_with_async)
        logger.success(f"{func.__name__} добавлен в очередь")
        return {"status": "queued", "task": func.__name__}

    return wrapper


def background_unique_without_session__(func: Callable) -> Callable:
    """
    Декоратор: одновременно выполняется только одна задача с таким именем
    сессия в аргументах используется только для получения app_state и background_tasks
    метод с таким декоратором должен сам создавать сессии:
    async with db_manager.session_maker() as session:
        validated_language: LanguagePairOut = await cls.__get_languages__(
            data.language, session
        )
    это для мультисессионных методов (postgresql, openai ...
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        session: TrackedAsyncSession = kwargs.get("session", None)
        if not session:
            raise ValueError(
                "session обязателен для декоратора @background_unique_with_async"
            )

        background_tasks = session._background_tasks
        app_state = session._app_state
        lock = _locks.setdefault(func.__name__, asyncio.Lock())
        logger.warning(func.__name__)

        async def task_with_lock():
            async with lock:
                logger.info(f"Запуск {func.__name__}")
                kwargs["app_state"] = app_state
                await func(*args, **kwargs)
                logger.info(f"Завершен {func.__name__}")

        background_tasks.add_task(task_with_lock)
        logger.success(f"{func.__name__} добавлен в очередь")
        return {"status": "queued", "task": func.__name__}

    return wrapper
