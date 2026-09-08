# app/support/tasting/router.py

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.routers.base import BaseRouter
from app.support import BaseIngredient, Body, Glassware, Scale, TastingNote
from app.support.tasting.schema import (
    BaseIngredientCreate,
    BaseIngredientCreateRelation,
    BodyCreate,
    BodyCreateRelation,
    GlasswareCreate,
    GlasswareCreateRelation,
    ScaleCreate,
    ScaleCreateRelation,
    TastingNoteCreate,
    TastingNoteCreateRelation,
)


class BaseIngredientRouter(BaseRouter):
    def __init__(self):
        super().__init__(
            model=BaseIngredient,
            prefix="/BaseIngredients".lower(),
        )

    async def create(
        self,
        request: Request,
        data: BaseIngredientCreate,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().create(request, data, session)

    async def create_relation(
        self,
        request: Request,
        data: BaseIngredientCreateRelation,
        session: AsyncSession = Depends(get_db),
    ):
        result = await super().create_relation(request, data, session)
        return result


class BodyRouter(BaseRouter):
    def __init__(self):
        super().__init__(
            model=Body,
            prefix="/Bodies".lower(),
        )

    async def create(
        self,
        request: Request,
        data: BodyCreate,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().create(request, data, session)

    async def create_relation(
        self,
        request: Request,
        data: BodyCreateRelation,
        session: AsyncSession = Depends(get_db),
    ):
        result = await super().create_relation(request, data, session)
        return result


class GlasswareRouter(BaseRouter):
    def __init__(self):
        super().__init__(
            model=Glassware,
            prefix="/Glasswares".lower(),
        )

    async def create(
        self,
        request: Request,
        data: GlasswareCreate,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().create(request, data, session)

    async def create_relation(
        self, data: GlasswareCreateRelation, session: AsyncSession = Depends(get_db)
    ):
        result = await super().create_relation(data, session)
        return result


class ScaleRouter(BaseRouter):
    def __init__(self):
        super().__init__(
            model=Scale,
            prefix="/Scales".lower(),
        )

    async def create(self, data: ScaleCreate, session: AsyncSession = Depends(get_db)):
        return await super().create(data, session)

    async def create_relation(
        self, data: ScaleCreateRelation, session: AsyncSession = Depends(get_db)
    ):
        result = await super().create_relation(data, session)
        return result


class TastingNoteRouter(BaseRouter):
    def __init__(self):
        super().__init__(
            model=TastingNote,
            prefix="/TastingNotes".lower(),
        )

    async def create(
        self,
        request: Request,
        data: TastingNoteCreate,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().create(request, data, session)

    async def create_relation(
        self,
        request: Request,
        data: TastingNoteCreateRelation,
        session: AsyncSession = Depends(get_db),
    ):
        result = await super().create_relation(request, data, session)
        return result
