# app.worker.py
import importlib
import sys
import traceback
from loguru import logger
from arq.connections import RedisSettings
from arq.worker import func as arq_func

from app.core.config.project_config import settings


async def background_func(ctx, module_path, attr_path, args, kwargs):
    logger.info(f"START {module_path}.{attr_path}")
    try:
        module = importlib.import_module(module_path)
        class_name, method_name = attr_path.rsplit(".", 1)
        cls = getattr(module, class_name)

        # Извлекаем декоратор (wrapper), но берем его прямо у класса,
        # чтобы он вел себя как обычная функция, либо вызываем через класс
        method = getattr(cls, method_name)

        # ВАЖНО: передаем маркер _run_now.
        # Так как method — это bound-метод класса, Python САМ подставит cls первым аргументом.
        # Мы передаем только оставшиеся *args и **kwargs.
        result = await method(*args, _run_now=True, **kwargs)

        logger.success(f"done: {result!r}")
        return result
    except Exception as e:
        logger.error(f"FAILED: {type(e).__name__}: {e}")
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
