# app.support.lwin.router.py
from fastapi import BackgroundTasks, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.routers.base import BaseRouter
from app.support.lwin.model import Lwin
from app.support.lwin.service import LwinService
from app.support.lwin.schemas import LwinCreate, LwinRead, LwinUpdate
from app.support.lwin.repository import LwinRepository


class LwinRouter(BaseRouter):
    def __init__(self):
        super().__init__(model=Lwin, prefix="/lwin")
        # self.service = LwinService
        # self.repo = LwinRepository

    async def create(
        self,
        request: Request,
        data: LwinCreate,
        session: AsyncSession = Depends(get_db),
    ) -> LwinRead:
        return await super().create(request, data, session)

    async def patch(
        self,
        request: Request,
        id: int,
        data: LwinUpdate,
        background_tasks: BackgroundTasks,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().patch(request, id, data, background_tasks, session)
