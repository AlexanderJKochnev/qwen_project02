# app.worker.py
import importlib
import sys
import traceback
from loguru import logger
from arq.connections import RedisSettings
from arq.worker import func as arq_func

from app.core.config.project_config import settings


async def background_func(
    ctx, module_path: str, attr_path: str, args: list, kwargs: dict
):
    logger.info(f"START {module_path}.{attr_path}, job_try={ctx.get('job_try')}")
    try:
        module = importlib.import_module(module_path)
        obj = module
        for part in attr_path.split("."):
            obj = getattr(obj, part)
        func = obj

        # разворачиваем декоратор: bound method -> wrapper -> оригинал
        raw = getattr(func, "__func__", func)  # wrapper (если bound)
        func = getattr(raw, "__original__", raw)  # оригинальный метод
        logger.debug(f"func resolved: {func}")

        result = await func(*args, **kwargs)
        logger.success(f"func done: {result!r}")
        return result
    except Exception as e:
        logger.error(f"background_func FAILED: {type(e).__name__}: {e}")
        logger.error(traceback.format_exc())
        raise


async def on_startup(ctx):
    logger.remove()
    logger.add(
        sys.stdout,
        level="DEBUG",
        format="{time:YYYY-MM-DD HH:mm:ss} | {level} | {name}:{function}:{line} - {message}",
        colorize=False,
    )
    logger.info("ARQ worker loguru настроен")


class WorkerSettings:
    redis_settings = RedisSettings(host="redis", port=6379, password=settings.REDIS_PWD)
    # Ключевое исправление: оборачиваем в arq_func с max_tries=1
    functions = [arq_func(background_func, max_tries=1)]
    on_startup = on_startup
    # Дополнительно отключаем retry на уровне Worker
    retry_jobs = False
