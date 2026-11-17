# app/tools/vector_pending_tasks.py
"""
методы для запуска задач в ARQ Worker
"""

from loguru import logger

from app.core.models.vector_tmp import Vector_tmp
from app.core.services.splade_search_service import (
    InvertedSparseSearch,
    SpladeCHService,
)
from app.core.utils.alchemy_utils import fetch_chunk
from app.core.utils.background_tasks import (
    redis_free_task,
)
from app.support import Item
from app.support.item.repository import ItemRepository
from app.core.utils.project_config_utils import tbl_name as table_name


@redis_free_task(unique=True, lock_timeout=600)
async def sync_with_clickhouse(*args, **kwargs):
    """
    перенос данных из Vector_tmp -> clickhouse.<model_name>_<settings.COMPOSE_PROJECT_NAME>
    """
    logger.info("sync_with_clickhouse started")
    service = InvertedSparseSearch
    await service.sync_sparse_batch_to_clickhouse()
    # service = SpladeCHService
    # result = await service.async_with_clickhouse()
    # logger.info(f"{result} records filled to clickhouse index")
    return


# -----fill search source-----
@redis_free_task
async def search_source_batch(
    item_ids: list[int], tbl_name: str = "item_test", **kwargs
):
    return await ItemRepository.fill_search_source_single(item_ids=item_ids)


@redis_free_task(unique=True, lock_timeout=600)
async def dispatch_search_source_batches(
    tbl_name: str = "item_test", batch_size: int = 1000, **kwargs
):
    """
    нарезает ids
    """
    tbl_name = table_name(Item)
    # logger.critical(f"dispatch_search_source_batches {tbl_name}")
    filters = {"search_source__isnull": True, "tbl": tbl_name}
    n = 0
    async for batch in fetch_chunk(Vector_tmp, batch_size=batch_size, filter=filters):
        # Ставим задачу простым вызовом функции
        await search_source_batch(item_ids=batch, tbl_name=tbl_name)
        n += 1
        logger.success(f"поставлена в очередь задача: {n}: search_source_batch")


# -----fill sparse_vec
@redis_free_task
async def process_vector_batch(
    item_ids: list[int], tbl_name: str = "item_test", **kwargs
):
    """
    обертка над методом класса - ARQ не дружит с методами класса
    эмбеддинг поля search_source и сохранение в таблицу VectorSparseTmp
    """
    return await ItemRepository.fill_vector_single(
        model=Vector_tmp,
        item_ids=item_ids,
    )


@redis_free_task(unique=True, lock_timeout=600)
async def dispatch_vector_batches(
    tbl_name: str = "item_test", batch_size: int = 64, **kwargs
):
    """
    нарезает ids для задачи process_vector_batch
    """
    tbl_name = table_name(Item)
    # filters = {"tbl": tbl_name, "vector_status": "p", "sparse_vec": None}
    filters = {"tbl": tbl_name, "vector_status": "p"}
    n = 0
    async for batch in fetch_chunk(Vector_tmp, batch_size=batch_size, filter=filters):
        # Ставим задачу простым вызовом функции
        await process_vector_batch(
            item_ids=batch,  # tbl_name=tbl_name
        )
        n += 1
        logger.success(f"поставлена в очередь задача: {n}: process_vector_batch")
    # ставим задачу синхронизации с clickhouse
    await sync_with_clickhouse()
    logger.success(f"поставлена в очередь задача: sync_with_clickhouse")
