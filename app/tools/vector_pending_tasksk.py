# app/tools/vector_pending_tasks.py
from sqlalchemy.ext.asyncio import session

from app.core.config.database.db_async import db_manager
from app.core.models.vector_tmp import Vector_tmp
from app.core.utils.background_tasks import redis_free_task
from app.core.utils.vector_tmp_fill import (
    build_batch_stmt,
    collect_text_paths,
    fill_search_content,
)
from app.support import Item, ItemReadRelation
from loguru import logger


@redis_free_task
async def vector_pending_task(*args, **kwargs):
    """
    заполнение search_content vector_tmp
    """
    logger.warning("vector_pending_task")
    """
    from sqlalchemy.dialects import postgresql

    tp = collect_text_paths(ItemReadRelation)
    stmt = build_batch_stmt(
        root_cls=Item,
        vector_table=Vector_tmp,
        text_paths=tp,
        fk_map={
            "drink.food_associations": "drink_id",
            "drink.varietal_associations": "drink_id",
        },
        last_id=0,
        batch_size=5,
    )
    print(
        stmt.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    return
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
