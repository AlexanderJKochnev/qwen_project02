# app.core.utils.background_tasks.py
"""
декораторы
"""

import pickle

import asyncio
from functools import wraps
from typing import Any, Callable

from arq.jobs import Job, JobStatus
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
from app.core.utils.alchemy_utils import fetch_chunk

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
                """
                # Фиксированный _job_id не даст создать дубль в очереди, пока задача ждет или идет
                enqueue_kwargs["_job_id"] = f"unique_job:{task_uid}"
                """
                if unique:
                    job_id = f"unique_job:{task_uid}"
                    existing_job = Job(job_id, pool)
                    status = await existing_job.status()

                    # Если предыдущая задача уже завершилась (complete) или не найдена —
                    # удаляем старый результат, чтобы освободить _job_id для нового запуска!
                    if status in (JobStatus.complete, JobStatus.not_found):
                        await pool.delete(f"arq:result:{job_id}")
                        await pool.delete(f"arq:job:{job_id}")

                    enqueue_kwargs["_job_id"] = job_id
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


# --------------------------------
import asyncio
from functools import wraps
import importlib
import logging
from typing import Any

logger = logging.getLogger(__name__)


def _resolve_model(model_or_path: Any):
    """Преобразует строку 'app.models.Vector_tmp' обратно в класс модели внутри воркера."""
    if not isinstance(model_or_path, str):
        return model_or_path
    module_path, class_name = model_or_path.rsplit(".", 1)
    mod = importlib.import_module(module_path)
    return getattr(mod, class_name)


def redis_db_batch_task(
    func=None,
    *,
    batch_arg: str = "item_ids",
    default_batch_size: int = 100,
    pk_col: str = "id",
    redis_concurrency: int = 50,
    unique_batches: bool = True,
):
    """
    Декоратор работает в 3 фазах, не требуя БД на стороне вызывающего клиента (listener):
    1. Вызов из listener/FastAPI -> ставит 1 легкую задачу-диспетчер в ARQ.
    2. Воркер (_dispatch_batches=True) -> читает ID из БД и нарезает батчи в ARQ.
    3. Воркер (_run_now=True) -> выполняет целевую функцию для одного батча.
    """

    def decorator(fn):
        module_path = fn.__module__
        attr_path = fn.__name__

        @wraps(fn)
        async def wrapper(*args, **kwargs):
            # =========================================================
            # ФАЗА 3: ВОРКЕР ВЫПОЛНЯЕТ ОДИН КОНКРЕТНЫЙ БАТЧ
            # =========================================================
            if kwargs.pop("_run_now", False):
                kwargs.pop("model", None)
                kwargs.pop("filters", None)
                kwargs.pop("batch_size", None)
                return await fn(*args, **kwargs)

            # =========================================================
            # ФАЗА 2: ВОРКЕР НАРЕЗАЕТ БАТЧИ ИЗ БД (здесь уже есть db_manager!)
            # =========================================================
            if kwargs.pop("_dispatch_batches", False):
                model = _resolve_model(kwargs.pop("model"))
                filters = kwargs.pop("filters", None)
                batch_size = kwargs.pop("batch_size", default_batch_size)
                shared_kwargs = {
                    k: v for k, v in kwargs.items() if k not in WORKER_INJECTED
                }

                pool = await get_pool()
                semaphore = asyncio.Semaphore(redis_concurrency)
                in_flight: set[asyncio.Task] = set()
                total_jobs = 0

                async def _enqueue(batch: list[Any]):
                    async with semaphore:
                        opts = {}
                        if unique_batches:
                            opts["_job_id"] = (
                                f"batch:{module_path}.{attr_path}:{batch}:{batch[-1]}"
                            )
                        await pool.enqueue_job(
                            "background_func",
                            module_path=module_path,
                            attr_path=attr_path,
                            args=[],
                            kwargs={
                                **shared_kwargs,
                                batch_arg: batch,
                                "_run_now": True,
                            },
                            **opts,
                        )

                async for batch in fetch_chunk(
                    model=model, batch_size=batch_size, filters=filters, pk_col=pk_col
                ):
                    task = asyncio.create_task(_enqueue(batch))
                    in_flight.add(task)
                    task.add_done_callback(in_flight.discard)
                    total_jobs += 1

                    if len(in_flight) >= redis_concurrency * 2:
                        done, _ = await asyncio.wait(
                            in_flight, return_when=asyncio.FIRST_COMPLETED
                        )
                        for d in done:
                            d.result()

                if in_flight:
                    await asyncio.gather(*in_flight)

                logger.info(
                    f"[{attr_path}] Воркер поставил батчей в очередь: {total_jobs}"
                )
                return {"jobs_count": total_jobs}

            # =========================================================
            # ФАЗА 1: ЛЕГКИЙ ВЫЗОВ ИЗ LISTENER / FASTAPI (без БД)
            # =========================================================
            model = kwargs.get("model")
            if model is None:
                raise ValueError(f"Для вызова '{attr_path}' требуется передать model")

            # Если передан класс модели — превращаем в строку 'module.Class' для сериализации в Redis
            if not isinstance(model, str):
                kwargs["model"] = f"{model.__module__}.{model.__name__}"

            clean_kwargs = {k: v for k, v in kwargs.items() if k not in WORKER_INJECTED}
            clean_kwargs["_dispatch_batches"] = True

            pool = await get_pool()
            job = await pool.enqueue_job(
                "background_func",
                module_path=module_path,
                attr_path=attr_path,
                args=list(args),
                kwargs=clean_kwargs,
                _job_id=f"dispatch:{module_path}.{attr_path}",  # Защита от дублей при частых NOTIFY
            )
            return {"dispatch_job_id": job.job_id if job else None}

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
