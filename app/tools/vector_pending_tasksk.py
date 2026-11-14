# app/tools/vector_pending_tasks.py
"""
методы для запуска задач в ARQ Worker
"""

from typing import List

from loguru import logger

from app.core.config.database.db_async import db_manager
from app.core.models.vector_tmp import Vector_tmp
from app.core.services.splade_search_service import SpladeCHService
from app.core.utils.background_tasks import (
    get_pool,
    redis_db_batch_task,
    redis_free_task,
)
from app.core.utils.common_utils import jprint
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
    #  во тут дополнить выбор таблицы/репозитория
    repository = ItemRepository
    count = 0
    while True:
        try:
            async with db_manager.session_maker() as session:
                response = await repository.fill_vector()
                logger.warning("vector_tmp_embed stop")
        except Exception as e:
            logger.error(f"vector_tmp_embed. {e}")
            count += 1
            if count > 10:
                return

    try:
        fn = sync_with_clickhouse
        pool = await get_pool()
        job = await pool.enqueue_job(
            "background_func",
            module_path=fn.__module__,  # путь к модулю с sync_with_clickhouse
            attr_path=fn.__name__,
            args=[],
            kwargs={},
        )
        logger.info(
            f"sync_with_clickhouse поставлена: {job.job_id if job else 'дубликат'}"
        )
    except Exception as e:
        logger.exception(f"Не удалось поставить sync_with_clickhouse: {e}")

    logger.info(f"результат всего/заполнено {response}")
    return response


@redis_db_batch_task(
    session_factory=db_manager.session_maker,
    batch_arg="item_ids",
    default_chunk_size=16,
)
async def vector_tmp_embed2(
    model,  # Vector_tmp или другая
    item_ids: list[int],
    tbl_name: str,
    session,  # инъектируется воркером
    httpx_client,  # инъектируется воркером
):
    """
    заполнение search_content vector_tmp
    """
    logger.warning("vector_tmp_embed start")
    #  во тут дополнить выбор таблицы/репозитория
    repository = ItemRepository

    result = await repository.fill_vector_single(
        model, item_ids, tbl_name, session, httpx_client
    )

    count = 0
    while True:
        try:
            async with db_manager.session_maker() as session:
                response = await repository.fill_vector()
                logger.warning("vector_tmp_embed stop")
        except Exception as e:
            logger.error(f"vector_tmp_embed. {e}")
            count += 1
            if count > 10:
                return

    try:
        fn = sync_with_clickhouse
        pool = await get_pool()
        job = await pool.enqueue_job(
            "background_func",
            module_path=fn.__module__,  # путь к модулю с sync_with_clickhouse
            attr_path=fn.__name__,
            args=[],
            kwargs={},
        )
        logger.info(
            f"sync_with_clickhouse поставлена: {job.job_id if job else 'дубликат'}"
        )
    except Exception as e:
        logger.exception(f"Не удалось поставить sync_with_clickhouse: {e}")

    logger.info(f"результат всего/заполнено {response}")
    return response


@redis_free_task(unique=True, lock_timeout=600)
async def sync_with_clickhouse(*args, **kwargs):
    """
    перенос данных из Vector_tmp -> clickhouse.<model_name>_<settings.COMPOSE_PROJECT_NAME>
    """
    logger.info("sync_with_clickhouse started")
    service = SpladeCHService
    result = await service.async_with_clickhouse()
    logger.info(f"{result} records filled to clickhouse index")
    return
