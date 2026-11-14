# app.tools.search_content_listener.py
#
# Слушает PostgreSQL NOTIFY 'search_content_ready' и ставит
# задачу в ARQ через redis_free_task (та же обёртка, что у вас).
#
# Запуск как отдельный процесс:
#   docker compose exec -w /app -i app python -m app.workers.search_content_listener
#
# Или как фоновая таска в FastAPI lifespan (см. ниже).
# проверка NOTIFY search_content_ready, 'test'; (из pg)

import asyncio
import sys
from loguru import logger
import asyncpg

from app.core.config.database.db_async import db_manager
from app.core.config.database.db_config import settings_db
from app.core.models.vector_tmp import Vector_tmp
from app.tools.vector_pending_tasksk import (
    sync_with_clickhouse,
    vector_pending_task,
    vector_tmp_embed,
    vector_tmp_embed2,
)

PG_DSN = settings_db.listener_database_url
# "postgresql://wine:wine1@wine_host:5432/wine_db"
# settings_db.django_database_url
CHANNEL = "search_content_ready"


async def _handle_notify(conn, pid, channel, payload):
    """
    Вызывается asyncpg на каждое NOTIFY.
    """
    try:
        logger.info(f"NOTIFY {channel}: {payload}")
        logger.critical(f"{payload=}")
        match payload:
            case "vector_tmp_embed":
                logger.warning("update_vector_tmp")
                # await vector_tmp_embed(_run_now=False)
                await vector_tmp_embed2(
                    model=Vector_tmp,
                    filters={
                        "tbl": "item",
                        "vector_status": "p",
                        "sparse_vec": None,
                    },
                    batch_size=50,
                    tbl_name="item_test",
                )
            case "embedding_finished":
                logger.warning("embedding_finished. let's go to clickhouse")
            case _:
                logger.warning("insert_vector_tmp")
                await vector_pending_task(_run_now=False)
    except Exception:
        logger.exception("Ошибка постановки задачи в ARQ")


async def run_listener():
    # 1. Первичная проверка при старте/рестарте контейнера
    logger.info("Инициализация db_manager")
    await db_manager.init()
    logger.info("Запуск листенера: проверяем задачи, накопившиеся за время простоя...")
    try:
        await vector_pending_task(_run_now=False)
        # await vector_tmp_embed(_run_now=False)
        await sync_with_clickhouse(_run_now=False)
        await vector_tmp_embed2(
            model=Vector_tmp,
            filters={
                "tbl": "item",
                "vector_status": "p",
                "sparse_vec": None,
            },
            batch_size=50,
            tbl_name="item_test",
        )

        logger.info("Первичная проверка успешно выполнена.")
    except Exception:
        logger.exception(
            "Предупреждение: не удалось выполнить первичный запуск vector_pending_task"
        )

    # 2. Подключение к PostgreSQL
    logger.info("Установка соединения с PostgreSQL...")
    logger.info(f"Листенер пытается подключиться к: {PG_DSN}")
    conn = await asyncpg.connect(PG_DSN)

    try:
        await conn.add_listener(CHANNEL, _handle_notify)
        logger.info(f"Успешно подписались на канал '{CHANNEL}'")

        # 3. Мониторинг живого соединения (Защита от "тихого" обрыва сети)
        while True:
            await asyncio.sleep(30)
            # Делаем легковесный запрос-пинг. Если сеть упала, тут вылетит ConnectionError
            await conn.execute("SELECT 1;")

    except (asyncpg.PostgresError, OSError) as e:
        logger.error(f"Критическая ошибка соединения или базы данных: {e}")
        # Выбрасываем ошибку наружу, чтобы python завершился с ненулевым кодом
        raise
    finally:
        logger.warning("Закрытие соединения с PostgreSQL...")
        try:
            await conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    logger.remove()  # Избегаем дублирования логов в loguru
    logger.add(
        sys.stdout,
        colorize=True,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | "
        "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        level="DEBUG",
        # enqueue=True,
        enqueue=False,
    )

    try:
        asyncio.run(run_listener())
    except KeyboardInterrupt:
        logger.info("Листенер корректно остановлен пользователем (SIGINT)")
        sys.exit(0)
    except Exception as e:
        logger.critical(f"Процесс завершился с ошибкой: {e}")
        sys.exit(1)  # Docker увидит код 1 и перезапустит контейнер
