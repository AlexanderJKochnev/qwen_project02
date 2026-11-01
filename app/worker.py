# app.worker.py
import importlib
from arq.connections import RedisSettings

from app.core.config.project_config import settings


async def background_func(ctx, func_path: str, args: list, kwargs: dict):
    """
    Универсальный исполнитель.
    func_path — "module.Class.method" или "module.func"
    args, kwargs — аргументы для вызова.
    """
    print(f"func_path = {func_path!r}")
    module_path, _, attr_path = func_path.rpartition(".")
    module = importlib.import_module(module_path)

    obj = module
    for part in attr_path.split("."):
        obj = getattr(obj, part)
    func = obj  # для classmethod — уже bound method
    result = await func(*args, **kwargs)
    return result

    from app.core.config.database.db_async import DatabaseManager

    async with DatabaseManager.session_maker() as session:
        try:
            result = await func(
                session=session,
                app_state=ctx.get("app_state"),
                *args,
                **kwargs,
            )
            await session.commit()
            return result
        except Exception:
            await session.rollback()
            raise


class WorkerSettings:
    redis_settings = RedisSettings(host="redis", port=6379, password=settings.REDIS_PWD)
    functions = [background_func]  # ← одна, навсегда
