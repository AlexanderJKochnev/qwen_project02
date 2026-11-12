# app.support.tools.router.py
from typing import Callable

from fastapi import APIRouter, Depends, Form, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from loguru import logger
from app.auth.dependencies import get_active_user_or_internal, get_current_api_user
from app.core.config.database.db_async import get_db
from app.core.config.database.sparse_client import SparseEmbedderError
from app.core.services.sparse_service import SparseService


class ToolsRouter:

    def __init__(
        self,
        auth_dependency: Callable = get_active_user_or_internal,
    ):
        self.prefix = "/tools"
        self.tags = [self.prefix.replace("/", "")]
        self.auth_dependency = auth_dependency
        # include_in_schema = kwargs.get("include_in_schema", True)
        self.router = APIRouter(
            prefix=self.prefix,
            tags=self.tags,
            # dependencies=[Depends(get_current_api_user)],
            dependencies=[Depends(self.auth_dependency)],
            # dependencies = [Depends(get_active_user_or_internal)],
            include_in_schema=True,
        )
        # auth_dependency: Callable = get_current_api_user,
        self.setup_routes()

    def setup_routes(self):
        """override it as follows"""
        self.router.add_api_route(
            "/sparse_test_compare",
            self.sparse_test_compare,
            methods=["POST"],  ## response_model=self.create_schema
            openapi_extra={"x-request-schema": None},
        )

    async def sparse_test_compare(
        self,
        phrase: str = Form(..., description="слово или фраза"),
        word: str = Form(..., description="слово или фраза"),
        session: AsyncSession = Depends(get_db),
    ):
        """тестирование модели разреженного перевода"""
        try:
            logger.warning(phrase)
            logger.warning(word)
            # service = SparseService
            # return await service.compare_two(phrase, word)
        except Exception as e:
            raise HTTPException(status_code=502, detail=str(e))
