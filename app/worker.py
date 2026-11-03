# app.worker.py
import importlib
import sys
import traceback
from loguru import logger
from arq.connections import RedisSettings
from arq.worker import func as arq_func

from app.core.config.database.db_async import db_manager
from app.core.config.database.openai_async import openai_provider
from app.core.config.project_config import settings


async def background_func(ctx, module_path, attr_path, args, kwargs):
    logger.info(f"START {module_path}.{attr_path}")
    try:
        module = importlib.import_module(module_path)

        if "." in attr_path:
            class_name, method_name = attr_path.rsplit(".", 1)
            cls = getattr(module, class_name)
            wrapped_method = getattr(cls, method_name)

            # Разворачиваем декоратор, если он есть, чтобы получить чистый метод
            method = getattr(wrapped_method, "__wrapped__", wrapped_method)

            # Для classmethod передаем cls явно, так как мы развернули bound-метод
            result = await method(cls, *args, **kwargs)
        else:
            wrapped_func = getattr(module, attr_path)

            # КЛЮЧЕВОЕ ИСПРАВЛЕНИЕ: Берем чистую функцию в обход декоратора
            func = getattr(wrapped_func, "__wrapped__", wrapped_func)

            # Маркер _run_now больше не нужен, так как декоратор не вызывается
            kwargs.pop("_run_now", False)
            kwargs["ctx"] = ctx

            result = await func(*args, **kwargs)

        logger.success(f"done: {result!r}")

        # --- ПРИНУДИТЕЛЬНАЯ ОЧИСТКА ДЛЯ СЕРИАЛИЗАТОРА ---
        kwargs.clear()
        args = []

        # Возвращаем None. Так как keep_result_s=0, ARQ даже не попытается это пиклить.
        return None

    except Exception as e:
        logger.error(f"FAILED: {type(e).__name__}: {e}")
        raise


async def on_startup(ctx):
    """
    logger.remove()
    logger.add(
        sys.stdout,
        level="DEBUG",
        format="{time:YYYY-MM-DD HH:mm:ss} | {level} | {name}:{function}:{line} - {message}",
        colorize=False,
    )
    """
    logger.remove()  # Удаляем стандартный обработчик
    std_id = logger.add(
        sys.stdout,
        colorize=True,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | "
        "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        level="DEBUG",
        enqueue=True,  # ВАЖНО: делает логирование неблокирующим (использует очередь)
    )
    """
    log_id = logger.add(
        "logs/app.log",
        rotation="50 MB",
        retention="5 days",
        compression="zip",
        enqueue=True,
    )
    """
    logger.info("ARQ worker loguru настроен")
    logger.info("ARQ воркер запускает полную инициализацию приложения...")

    # 2. ЖЕСТКИЙ ИМПОРТ ВСЕГО ПРИЛОЖЕНИЯ
    # Импортируя main, мы заставляем Python загрузить абсолютно все модули,
    # роутеры, сервисы и декораторы в точно таком же порядке, как это делает FastAPI.
    try:
        import app.main  # Замените на правильный путь к вашему main.py

        logger.success("Все модули приложения и реестры успешно импортированы в воркер")
    except Exception as e:
        logger.error(f"Ошибка при импорте app.main: {e}")
        raise e

    db_manager.init()
    await db_manager.check_connection()

    # Записываем фабрику сессий в контекст ARQ воркера
    ctx["session_maker"] = db_manager.session_maker
    logger.info("session_maker успешно добавлен в контекст ctx воркера")
    logger.info("OpenAIProvider готов к ленивой инициализации в воркере")


async def on_shutdown(ctx):
    logger.info("Закрытие пула соединений воркера...")
    await db_manager.close()
    await openai_provider.close()  # <--- Освобождаем ресурсы httpx.AsyncClient
    logger.info("Все соединения воркера успешно закрыты")


class WorkerSettings:
    redis_settings = RedisSettings(host="redis", port=6379, password=settings.REDIS_PWD)
    # оборачиваем в arq_func с max_tries=1 (одна попытка что бы не молотил в случае ошибки
    # keep_result_s=0 - не сохранять результат фунцкии в redis (что бы не раздувать базу данных)
    functions = [arq_func(background_func, max_tries=1)]
    keep_result = 0
    on_startup = on_startup
    on_shutdown = on_shutdown
    # Дополнительно отключаем retry на уровне Worker
    retry_jobs = False
