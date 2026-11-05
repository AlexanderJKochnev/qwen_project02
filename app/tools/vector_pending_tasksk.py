# app/tools/vector_pending_tasks.py
from app.core.utils.background_tasks import redis_free_task


@redis_free_task
async def vector_pending_task(*args, **kwargs):
    """
    Дёргает воркер Фазы 2: «проверь pending items и посчитай векторы».
    Реализацию Фазы 2 обсудим отдельно — пока заглушка.
    """
    # Здесь будет вызов claim_batch + process_batch (Фаза 2)
    # Пример:
    # from app.workers.vector_worker import run_once
    # await run_once()
    pass
