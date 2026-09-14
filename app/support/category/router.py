# app/support/category/router.py
from fastapi import BackgroundTasks, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.routers.base import BaseRouter
from app.core.routers.translate_router import TranslateRouter
from app.support.category.model import Category

# from app.support.category.repository import CategoryRepository
from app.support.category.schemas import (
    CategoryCreate,  # CategoryCreateRelation,
    CategoryUpdate,
)

# from app.support.category.service import CategoryService


class CategoryRouter(
    TranslateRouter, BaseRouter
):  # [CategoryCreate, CategoryUpdate, CategoryRead]):
    def __init__(self):
        super().__init__(
            model=Category,
            prefix="/categories",
        )

    async def create(
        self,
        request: Request,
        data: CategoryCreate,
        session: AsyncSession = Depends(get_db),
        # background_tasks: BackgroundTasks = BackgroundTasks(),
    ):
        return await super().create(request, data, session)

    async def create_relation(
        self, request, data: CategoryCreate, session: AsyncSession = Depends(get_db)
    ):
        result = await super().create_relation(request, data, session)
        return result
