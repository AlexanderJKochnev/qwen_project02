# app/tools/vector_pending_tasks.py
from sqlalchemy.ext.asyncio import session

from app.core.config.database.db_async import db_manager
from app.core.models.vector_tmp import Vector_tmp
from app.core.utils.background_tasks import redis_free_task
from app.core.utils.vector_tmp_fill import fill_search_content
from app.support import Item, ItemReadRelation
from loguru import logger


@redis_free_task
async def vector_pending_task(*args, **kwargs):
    """
    заполнение search_content vector_tmp
    """
    # Здесь будет вызов claim_batch + process_batch (Фаза 2)
    # Пример:
    # from app.workers.vector_worker import run_once
    # await run_once()
    logger.warning("vector_pending_task")
    async with db_manager.session_maker() as session:
        n = await fill_search_content(
            session,
            root_cls=Item,
            vector_table=Vector_tmp,
            schema_cls=ItemReadRelation,
            batch_size=3000,
            pause=0.05,
        )
        print("updated:", n)
