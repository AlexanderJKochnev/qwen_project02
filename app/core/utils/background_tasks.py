# app.core.utils.background_tasks.py
"""
декораторы
"""

import asyncio
import importlib
import inspect
from functools import wraps
from typing import Any, Callable

from arq import create_pool
from arq.connections import RedisSettings
from arq.jobs import Job, JobStatus
from loguru import logger

from app.core.config.database.db_async import db_manager, TrackedAsyncSession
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


def _resolve_model(model_or_path: Any):
    """Преобразует строковый путь 'app.models.ModelName' в класс внутри воркера."""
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
    Универсальный декоратор для батч-задач.
    Полностью совместим со стандартным background_func без его изменения.
    """

    def decorator(fn):
        module_path = fn.__module__
        attr_path = fn.__name__
        sig = inspect.signature(fn)

        @wraps(fn)
        async def wrapper(*args, **kwargs):
            # Извлекаем оба служебных флага сразу, чтобы они никогда не попали в fn
            is_run_now = kwargs.pop("_run_now", False)
            is_dispatch = kwargs.pop("_dispatch_batches", False)

            # =========================================================
            # ФАЗА 2: ВОРКЕР НАРЕЗАЕТ БАТЧИ ИЗ БД (приоритет выше _run_now!)
            # =========================================================
            if is_dispatch:
                bound = sig.bind_partial(*args, **kwargs)
                bound.apply_defaults()
                call_args = dict(bound.arguments)
                for param_name, param in sig.parameters.items():
                    if param.kind == inspect.Parameter.VAR_KEYWORD:
                        call_args.update(call_args.pop(param_name, {}))

                target_model = _resolve_model(call_args.pop("model"))
                target_filters = call_args.pop("filters", None)
                b_size = call_args.pop("batch_size", default_batch_size)
                call_args.pop(batch_arg, None)

                shared_kwargs = {
                    k: v for k, v in call_args.items() if k not in WORKER_INJECTED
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
                                f"batch:{module_path}.{attr_path}:{batch[0]}:{batch[-1]}"
                            )
                        await pool.enqueue_job(
                            "background_func",
                            module_path=module_path,
                            attr_path=attr_path,
                            args=[],
                            kwargs={**shared_kwargs, batch_arg: batch},
                            **opts,
                        )

                async for batch in fetch_chunk(
                    target_model,
                    batch_size=b_size,
                    filter=target_filters,
                    pk_col=pk_col,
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

                logger.info(f"[{attr_path}] Поставлено батчей: {total_jobs}")
                return {"jobs_count": total_jobs}

            # =========================================================
            # ФАЗА 3: ВОРКЕР ВЫПОЛНЯЕТ ОДИН БАТЧ
            # =========================================================
            if is_run_now:
                for sys_arg in ("model", "filters", "batch_size"):
                    if sys_arg not in sig.parameters:
                        kwargs.pop(sys_arg, None)
                return await fn(*args, **kwargs)

            # =========================================================
            # ФАЗА 1: ВЫЗОВ ИЗ LISTENER / ON_STARTUP (ставит диспетчер в ARQ)
            # =========================================================
            bound = sig.bind_partial(*args, **kwargs)
            bound.apply_defaults()
            call_args = dict(bound.arguments)
            for param_name, param in sig.parameters.items():
                if param.kind == inspect.Parameter.VAR_KEYWORD:
                    call_args.update(call_args.pop(param_name, {}))

            target_model = call_args.get("model")
            if target_model is None:
                raise ValueError(
                    f"Для '{attr_path}' не передан model и не задан по умолчанию"
                )

            if not isinstance(target_model, str):
                call_args["model"] = (
                    f"{target_model.__module__}.{target_model.__name__}"
                )

            call_args.pop(batch_arg, None)
            clean_kwargs = {
                k: v for k, v in call_args.items() if k not in WORKER_INJECTED
            }
            clean_kwargs.setdefault("batch_size", default_batch_size)
            clean_kwargs["_dispatch_batches"] = True

            pool = await get_pool()
            dispatch_id = f"dispatch:{module_path}.{attr_path}"

            existing = Job(dispatch_id, pool)
            if await existing.status() in (JobStatus.complete, JobStatus.not_found):
                await pool.delete(f"arq:result:{dispatch_id}")
                await pool.delete(f"arq:job:{dispatch_id}")

            job = await pool.enqueue_job(
                "background_func",
                module_path=module_path,
                attr_path=attr_path,
                args=[],
                kwargs=clean_kwargs,
                _job_id=dispatch_id,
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
