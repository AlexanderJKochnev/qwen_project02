# app/support/subregion/router.py

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.routers.base import BaseRouter
from app.support.subregion.model import Subregion
from app.support.subregion.schemas import SubregionCreate, SubregionCreateRelation


class SubregionRouter(BaseRouter):
    def __init__(self):
        super().__init__(
            model=Subregion,
            prefix="/subregions",
        )
        """self.create_response_schema = SubregionRead
        try:
            self.setup_routes()
        except Exception as e:
            print(f'===============subregion routert error {e}==========')
        """

    async def create(
        self,
        request: Request,
        data: SubregionCreate,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().create(request, data, session)

    async def create_relation(
        self,
        request: Request,
        data: SubregionCreateRelation,
        session: AsyncSession = Depends(get_db),
    ):
        result = await super().create_relation(request, data, session)
        return result
