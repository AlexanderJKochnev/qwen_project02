# app/support/country/auth.py

from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import Depends, BackgroundTasks
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.routers.base import BaseRouter
from app.support.country.model import Country

# from app.support.country.repository import CountryRepository
from app.support.country.schemas import (
    CountryRead,
    CountryCreate,
    CountryUpdate,
    CountryCreateRelation,
    CountryCreateResponseSchema,
)

# from app.support.country.service import CountryService


class CountryRouter(BaseRouter):
    def __init__(self):
        super().__init__(model=Country, prefix="/countries")

    async def create(
        self,
        request: Request,
        data: CountryCreate,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().create(request, data, session)

    async def patch(
        self,
        request: Request,
        id: int,
        data: CountryUpdate,
        background_tasks: BackgroundTasks,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().patch(request, id, data, background_tasks, session)
