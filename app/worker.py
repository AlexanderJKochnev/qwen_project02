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

# модули с глобальными переменными для передачи в ARQ
MODULES_TO_REGISTER = [
    "app.core.services.translate_service2",
    "app.service_registry",
    # "app.core.models.some_model",  # импортируйте модули с моделями-справочниками
    # "app.core.repositories.some_repo",
]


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
    # Ключевое исправление: оборачиваем в arq_func с max_tries=1
    functions = [arq_func(background_func, max_tries=1)]
    on_startup = on_startup
    on_shutdown = on_shutdown
    # Дополнительно отключаем retry на уровне Worker
    retry_jobs = False
