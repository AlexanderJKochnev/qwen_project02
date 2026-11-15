# app.worker.py
import importlib
import sys
import traceback

from arq import cron
from loguru import logger
from arq.connections import RedisSettings
from arq.worker import func as arq_func

from app.core.config.database.click_async import ch_manager
from app.core.config.database.db_async import db_manager
from app.core.config.database.openai_async import openai_provider
from app.core.config.database.seaweed_async import sw_manager
from app.core.config.project_config import settings
from app.core.utils.background_tasks import get_pool
from app.tools.vector_pending_tasksk import (
    dispatch_search_source_batches,
    dispatch_vector_batches,
    sync_with_clickhouse,
    vector_pending_task,
    # vector_tmp_embed,
    # vector_tmp_embed_batch,
)


async def background_func(ctx, module_path, attr_path, args, kwargs):
    # logger.info(f"START {module_path}.{attr_path}")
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

        # logger.success(f"done: {result!r}")

        # --- ПРИНУДИТЕЛЬНАЯ ОЧИСТКА ДЛЯ СЕРИАЛИЗАТОРА ---
        kwargs.clear()
        args = []

        # Возвращаем None. Так как keep_result_s=0, ARQ даже не попытается это пиклить.
        return None

    except Exception as e:
        logger.error(f"FAILED: {type(e).__name__}: {e}")
        raise


async def on_startup(ctx):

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
        import app.main

        logger.success("Все модули приложения и реестры успешно импортированы в воркер")
    except Exception as e:
        logger.error(f"Ошибка при импорте app.main: {e}")
        raise e
    # 3. ПОСЛЕДОВАТЕЛЬНАЯ ИНИЦИАЛИЗАЦИЯ ПОДКЛЮЧЕНИЙ (Порядок критичен!)
    try:
        # 3.1. PostgreSQL
        db_manager.init()
        await db_manager.check_connection()
        logger.success("✅ ARQ: PostgreSQL пул запущен.")

        # 3.2. ClickHouse (Настраивает фабрику ch_manager.repo_factory)
        await ch_manager.connect()
        logger.success("✅ ARQ: ClickHouse пул и фабрика репозиториев готовы.")

        # 3.3. SeaweedFS (Использует aiohttp сессию воркера)
        await sw_manager.start()
        logger.success("✅ ARQ: SeaweedFS клиент запущен.")
        # Провайдер OpenAI готов к ленивой инициализации при первом вызове
    except Exception as init_err:
        logger.critical(f"Критическая ошибка старта пулов в воркере: {init_err}")
        raise init_err

    # 4. Запись менеджеров в контекст ARQ (на всякий случай)
    ctx["session_maker"] = db_manager.session_maker
    ctx["ch_manager"] = ch_manager
    ctx["sw_manager"] = sw_manager

    logger.success("🚀 ARQ воркер полностью готов к обработке задач!")
    # Проверяем и ставим в очередь всё, что накопилось в БД, при КАЖДОМ старте воркера
    try:
        pool = await get_pool()
        stale_keys = await pool.keys("arq:in-progress:unique_job:*")
        if stale_keys:
            await pool.delete(*stale_keys)
        await dispatch_vector_batches()
        # await vector_tmp_embed_batch(_run_now=False)
        # await vector_tmp_embed(_run_now=False)
        await dispatch_search_source_batches()
        # await vector_pending_task(_run_now=False)
        await sync_with_clickhouse()
        logger.success(
            "✅ ARQ: Проверка накопившихся задач при старте воркера выполнена."
        )
    except Exception as e:
        logger.error(f"Ошибка первичной постановки задач при старте воркера: {e}")


async def on_shutdown(ctx):
    """
    Цивилизованное закрытие всех пулов соединений текущего процесса воркера.
    """
    logger.info("Закрытие пулов соединений воркера...")
    await db_manager.close()
    await openai_provider.close()
    await ch_manager.close()
    await sw_manager.stop()
    logger.success("Все соединения процесса воркера успешно закрыты.")


async def cron_check_pending_tasks(ctx):
    """Страховочный подборщик: раз в 10 минут проверяет, не остались ли необработанные записи."""
    # await vector_pending_task(_run_now=False)
    await sync_with_clickhouse()
    # await vector_tmp_embed(_run_now=False)
    # await vector_tmp_embed_batch(_run_now=False)
    await dispatch_search_source_batches()
    await dispatch_vector_batches()


class WorkerSettings:
    redis_settings = RedisSettings(host="redis", port=6379, password=settings.REDIS_PWD)
    # оборачиваем в arq_func с max_tries=1 (одна попытка что бы не молотил в случае ошибки
    # keep_result_s=0 - не сохранять результат фунцкии в redis (что бы не раздувать базу данных)
    functions = [arq_func(background_func, max_tries=1)]
    keep_result = 0
    on_startup = on_startup
    on_shutdown = on_shutdown
    job_timeout = 360000
    retry_jobs = True
    max_tries = 5
    allow_abort_jobs = True
    # 2. Даем воркеру 30 секунд на корректное завершение текущего батча при рестарте
    job_completion_wait = 30
    cron_jobs = [cron(cron_check_pending_tasks, minute={0, 10, 20, 30, 40, 50})]
