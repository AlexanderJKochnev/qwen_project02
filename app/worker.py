# app.worker.py
import importlib
import sys

from arq.connections import RedisSettings
from loguru import logger

from app.core.config.project_config import settings


async def background_func(
    ctx, module_path: str, attr_path: str, args: list, kwargs: dict
):
    """
    Универсальный исполнитель.
    func_path — "module.Class.method" или "module.func"
    args, kwargs — аргументы для вызова.
    """
    module = importlib.import_module(module_path)  # ← импортируем именно модуль
    obj = module
    for part in attr_path.split("."):
        obj = getattr(obj, part)
    func = obj
    result = await func(*args, **kwargs)


async def on_startup(ctx):
    # Настраиваем loguru для worker-процесса
    logger.remove()  # убираем дефолтный handler (stderr)
    logger.add(
        sys.stdout,  # ← важно: stdout, чтобы docker logs видел
        level="DEBUG",  # или "INFO"
        format="{time:YYYY-MM-DD HH:mm:ss} | {level} | {name}:{function}:{line} - {message}",
        colorize=False,  # в контейнере цвета не нужны
    )
    logger.info("ARQ worker loguru настроен")


class WorkerSettings:
    redis_settings = RedisSettings(host="redis", port=6379, password=settings.REDIS_PWD)
    functions = [background_func]  # ← одна, навсегда
    on_startup = on_startup
    max_tries = 1  # ← отключить автоматические повторы
    retry_jobs = False  # ← не повторять при CancelledError/Retry
