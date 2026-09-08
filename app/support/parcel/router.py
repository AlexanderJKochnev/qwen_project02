# app.support.parcel.router.py
from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.routers.base import BaseRouter
from app.support.parcel.model import Parcel, Site

# from app.support.parcel.repository import ProducerRepository
from app.support.parcel.schemas import ParcelCreate, SiteCreate, SiteCreateRelation

# импорт ниже инициализирует сервисы
from app.support.parcel.service import ParcelService, SiteService  # noqa: F401


class ParcelRouter(BaseRouter):
    def __init__(self):
        super().__init__(
            model=Parcel,
            prefix="/parcel",
        )

    async def create(
        self,
        request: Request,
        data: ParcelCreate,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().create(request, data, session)


class SiteRouter(BaseRouter):
    def __init__(self):
        super().__init__(
            model=Site,
            prefix="/site",
        )

    async def create(
        self,
        request: Request,
        data: SiteCreate,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().create(request, data, session)

    async def create_relation(
        self,
        request: Request,
        data: SiteCreateRelation,
        session: AsyncSession = Depends(get_db),
    ):
        result = await super().create_relation(request, data, session)
        return result
