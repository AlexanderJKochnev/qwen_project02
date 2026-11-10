# app/tools/vector_pending_tasks.py
from sqlalchemy.ext.asyncio import session

from app.core.config.database.db_async import db_manager
from app.core.models.vector_tmp import Vector_tmp
from app.core.utils.background_tasks import redis_free_task
from app.core.utils.common_utils import jprint
from app.core.utils.vector_tmp_fill import (
    build_batch_stmt,
    collect_text_paths,
    fill_search_content,
)
from app.support import Item, ItemReadRelation
from loguru import logger

from app.support.drink.repository import DrinkRepository
from app.support.item.repository import ItemRepository


@redis_free_task
async def vector_pending_task(*args, **kwargs):
    """
    заполнение search_content vector_tmp
    """
    logger.warning("vector_pending_task")
    from sqlalchemy.dialects import postgresql

    queries = (
        ItemRepository.from_clause,
        # DrinkRepository.varietal_agg,
        # DrinkRepository.food_agg,
    )
    for n, query in enumerate(queries):
        print(f"==========={n}=========")
        print(
            query().compile(
                dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
            )
        )
    return
    print(
        query.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    async with db_manager.session_maker() as session:
        response = await session.execute(query)
        result = response.scalars().all()
        jprint(result)
    return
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
