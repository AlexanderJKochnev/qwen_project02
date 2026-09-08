# app/support/food/auth.py

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.routers.base import BaseRouter
from app.support.food.model import Food
from app.support.food.schemas import FoodCreate, FoodCreateRelation


class FoodRouter(BaseRouter):
    def __init__(self):
        super().__init__(
            model=Food,
            prefix="/foods",
        )

    async def create(
        self,
        request: Request,
        data: FoodCreate,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().create(request, data, session)

    async def create_relation(
        self,
        request: Request,
        data: FoodCreateRelation,
        session: AsyncSession = Depends(get_db),
    ):
        result = await super().create_relation(request, data, session)
        return result
