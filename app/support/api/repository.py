# app.support.api.repository.py
from typing import List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.types import ModelType
from app.support import Item
from app.support.item.repository import ItemRepository


class ApiRepository(ItemRepository):
    model = Item

    @classmethod
    async def get_by_ids(
        cls, ids_sorted: Tuple[int, ...], session: AsyncSession
    ) -> Optional[List[ModelType]]:
        """
        get records by ids tuple
        получение с сортировкой по списку ids_sorted (должен содержать только уникальные элементы)
        СОРТИРОВКА РЕЗУЛЬТАТА СООТВЕСТВУЕТ ПОРЯДКУ В ИСХОДНОМ ids_sorted
        """
        model = cls.model
        stmt = (
            cls.get_query()
            .where(model.id.in_(ids_sorted))
            .order_by(func.array_position(ids_sorted, model.id))
        )
        result: Optional[List[ModelType]] = await cls.nonpagination(stmt, session)
        return result
