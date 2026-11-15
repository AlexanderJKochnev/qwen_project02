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
async def sync_with_clickhouse(*args, **kwargs):
    """
    перенос данных из Vector_tmp -> clickhouse.<model_name>_<settings.COMPOSE_PROJECT_NAME>
    """
    logger.info("sync_with_clickhouse started")
    service = SpladeCHService
    result = await service.async_with_clickhouse()
    logger.info(f"{result} records filled to clickhouse index")
    return


# -----fill search source
@redis_free_task
async def search_source_batch(
    item_ids: list[int], tbl_name: str = "item_test", **kwargs
):
    return await ItemRepository.fill_search_source_single(
        item_ids=item_ids,
    )


@redis_free_task(unique=True, lock_timeout=600)
async def dispatch_search_source_batches(
    tbl_name: str = "item_test", batch_size: int = 1000, **kwargs
):
    """
    нарезает ids
    """
    logger.critical("dispatch_search_source_batches")
    filters = {"search_source__isnull": True, "tbl": tbl_name}

    async for batch in fetch_chunk(Vector_tmp, batch_size=batch_size, filter=filters):
        # Ставим задачу простым вызовом функции
        await search_source_batch(
            item_ids=batch,  # tbl_name=tbl_name
        )


# -----fill sparse_vec
@redis_free_task
async def process_vector_batch(
    item_ids: list[int], tbl_name: str = "item_test", **kwargs
):
    return await ItemRepository.fill_vector_single(
        model=Vector_tmp,
        item_ids=item_ids,
    )


@redis_free_task(unique=True, lock_timeout=600)
async def dispatch_vector_batches(
    tbl_name: str = "item_test", batch_size: int = 64, **kwargs
):
    """
    нарезает ids
    """
    filters = {"tbl": tbl_name, "vector_status": "p", "sparse_vec": None}

    async for batch in fetch_chunk(Vector_tmp, batch_size=batch_size, filter=filters):
        # Ставим задачу простым вызовом функции
        await process_vector_batch(
            item_ids=batch,  # tbl_name=tbl_name
        )
