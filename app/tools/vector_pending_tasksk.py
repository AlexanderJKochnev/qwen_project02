# app/tools/vector_pending_tasks.py

from loguru import logger

from app.core.config.database.db_async import db_manager
from app.core.models.vector_tmp import Vector_tmp
from app.core.utils.background_tasks import get_pool, redis_free_task
from app.core.utils.vector_tmp_fill import (
    fill_search_content,
)
from app.support import Item, ItemReadRelation
from app.support.item.repository import ItemRepository


@redis_free_task(unique=True, lock_timeout=600)
async def vector_pending_task(*args, **kwargs):
    """
    заполнение search_content vector_tmp
    """
    logger.warning("vector_pending_task start")
    """
    from sqlalchemy.dialects import postgresql
    query = ItemRepository.from_clause()
    print(
        query.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    return
    """
    repository = ItemRepository
    async with db_manager.session_maker() as session:
        response = await repository.fill_search_source(session)
        logger.warning("vector_pending_task stop")
    logger.info(f"результат всего/заполнено {response}")
    return response

    """
    async with db_manager.session_maker() as session:
        n = await fill_search_content(
            session,
            root_cls=Item,
            vector_table=Vector_tmp,
            schema_cls=ItemReadRelation,
            fk_map={
                "drink.varietal_associations": "drink_id",
                "drink.food_associations": "drink_id",
            },
            batch_size=3000,
            pause=0.05,
        )
        print("updated:", n)
    """


@redis_free_task(unique=True, lock_timeout=600)
async def vector_tmp_embed(*args, **kwargs):
    """
    заполнение search_content vector_tmp
    """
    logger.warning("vector_tmp_embed start")
    repository = ItemRepository
    async with db_manager.session_maker() as session:
        response = await repository.fill_vector()
        logger.warning("vector_tmp_embed stop")

    try:
        pool = await get_pool()
        await pool.publish(
            "channel:search_content_ready",
            "embedding_finished",
        )
        logger.info("Уведомление о завершении vector_tmp_embed отправлено")
    except Exception as e:
        logger.exception(f"Не удалось отправить уведомление: {e}")
    logger.info(f"результат всего/заполнено {response}")
    return response
