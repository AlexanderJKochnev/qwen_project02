# app/tools/vector_pending_tasks.py
"""
методы для запуска задач в ARQ Worker
"""

from typing import List

from loguru import logger

from app.core.config.database.db_async import db_manager
from app.core.models.vector_tmp import Vector_tmp
from app.core.repositories.sqlalchemy_repository import tbl_name
from app.core.services.splade_search_service import SpladeCHService
from app.core.utils.alchemy_utils import fetch_chunk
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
    logger.critical("vector_TMP_embed start")
    return
    #  во тут дополнить выбор таблицы/репозитория
    repository = ItemRepository
    return
    # response = await repository.fill_vector()
    logger.critical("vector_tmp_embed stop")
    res = await sync_with_clickhouse(_run_now=False)
    logger.info(f"sync_with_clickhouse поставлена: {res}")
    logger.info(f"результат всего/заполнено {response}")
    return response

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


@redis_db_batch_task
async def vector_tmp_embed_batch(
    item_ids: list[int] | None = None,
    model: str | type = "app.models.Vector_tmp",  # Укажите реальный путь до Vector_tmp
    filters: dict | None = None,
    batch_size: int = 16,
):
    """
    Обрабатывает батч записей из Vector_tmp.
    При вызове без параметров подставляет дефолты и ставит батчи в ARQ.
    """
    logger.critical("vector_TMP_embed_batch start")
    repository = ItemRepository
    model = Item
    tbl_name = tbl_name(model)
    if filters is None:
        filters = {"tbl": tbl_name, "vector_status": "p", "sparse_vec": None}

    if not item_ids:
        return 0
    logger.critical("vector_TMP_embed_batch end")
    return await ItemRepository.fill_vector_single(
        model=Vector_tmp,
        item_ids=item_ids,
        tbl_name=tbl_name,
    )


@redis_free_task
async def process_vector_batch(item_ids: list[int], tbl_name: str = "item_test", **kwargs):
    logger.info(f"fill_vector_single.start")
    return await ItemRepository.fill_vector_single(
        model=Vector_tmp,
        item_ids=item_ids,
        # tbl_name=tbl_name,
    )


@redis_free_task(unique=True, lock_timeout=600)
async def dispatch_vector_batches(tbl_name: str = "item_test", batch_size: int = 16, **kwargs):
    filters = {"tbl": tbl_name, "vector_status": "p", "sparse_vec": None}

    async for batch in fetch_chunk(Vector_tmp, batch_size=batch_size, filter=filters):
        # Ставим задачу простым вызовом функции
        await process_vector_batch(
            item_ids=batch,  # tbl_name=tbl_name
        )
