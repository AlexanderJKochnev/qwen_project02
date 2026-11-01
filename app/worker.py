# app.worker.py
import importlib
from arq.connections import RedisSettings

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


class WorkerSettings:
    redis_settings = RedisSettings(host="redis", port=6379, password=settings.REDIS_PWD)
    functions = [background_func]  # ← одна, навсегда
