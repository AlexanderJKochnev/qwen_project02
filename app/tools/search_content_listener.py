# app.tools.search_content_listener.py
#
# Слушает PostgreSQL NOTIFY 'search_content_ready' и ставит
# задачу в ARQ через redis_free_task (та же обёртка, что у вас).
#
# Запуск как отдельный процесс:
#   docker compose exec -w /app -i app python -m app.workers.search_content_listener
#
# Или как фоновая таска в FastAPI lifespan (см. ниже).

import asyncio
import sys

from loguru import logger

import asyncpg

from app.core.config.database.db_config import settings_db
from app.workers.tasks import vector_pending_task  # ваш redis_free_task-метод

PG_DSN = settings_db.django_database_url
CHANNEL = "search_content_ready"

# safety net: раз в N секунд будим воркер, даже если NOTIFY потерялся
FALLBACK_INTERVAL = 60


async def _handle_notify(conn, pid, channel, payload):
    """Вызывается asyncpg на каждое NOTIFY."""
    try:
        logger.info(f"NOTIFY {channel}: {payload}")
        await vector_pending_task(_run_now=False)
    except Exception:
        logger.exception("Ошибка постановки задачи в ARQ")


async def _fallback_loop():
    """Периодический пинг — на случай потерянных NOTIFY (рестарт listener и т.п.)."""
    while True:
        await asyncio.sleep(FALLBACK_INTERVAL)
        try:
            await vector_pending_task(_run_now=False)
        except Exception:
            logger.exception("Ошибка fallback-постановки задачи в ARQ")


async def run_listener():
    conn = await asyncpg.connect(PG_DSN)
    await conn.add_listener(CHANNEL, _handle_notify)
    logger.info(f"Listening on '{CHANNEL}'")

    fallback = asyncio.create_task(_fallback_loop())
    try:
        # держим соединение живым
        while True:
            await asyncio.sleep(3600)
    finally:
        fallback.cancel()
        await conn.close()


if __name__ == "__main__":
    # logging.basicConfig(level=logging.INFO)
    std_id = logger.add(
        sys.stdout,
        colorize=True,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | "
        "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        level="DEBUG",
        enqueue=True,  # ВАЖНО: делает логирование неблокирующим (использует очередь)
    )
    asyncio.run(run_listener())
