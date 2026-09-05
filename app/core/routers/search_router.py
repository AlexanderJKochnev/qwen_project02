# app/core/routers/search_router.py
from typing import List, Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.database.db_async import get_db
from app.core.routers.base import TService
from app.core.services.search_service import SearchCHService
from app.core.types import ModelType
from app.dependencies import get_clickhouse_repository_factory


class SearchRouter:
    """
    ставить перед BaseRouter
    mixin for base router. not for one alone using
    thus it have follows:
    self.model = model
    self.repo = get_repo(model)
    self.service: TService = get_service(model)
    """

    router: APIRouter
    model: ModelType
    service: TService

    search_field = "search_content"

    def setup_routes(self):
        self.router.add_api_route(
            "/find/search",
            self.search_items,
            methods=["GET"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/find/search_keyset",
            self.search_items_keyset,
            methods=["GET"],
            openapi_extra={"x-request-schema": None},
        )

        # ---ниже подтягиваются остальные маршруты из базового роутера---
        next_method = getattr(super(), "setup_routes", None)
        if next_method:
            next_method()

    async def search_items(
        self,
        request: Request,
        q: str = Query(None, min_length=1, description="Поисковый запрос"),
        session: AsyncSession = Depends(get_db),
        limit: int = Query(10, description="размер страницы"),
    ):
        service: TService = self.service  # SearchService
        query_data = await service.search_items(request, q, limit, session)
        return query_data

    async def search_items_keyset(
        self,
        request: Request,
        search_str: str = Query(
            None,
            description="Поисковый запрос (при отсутствии значения - выдает все записи?)",
        ),
        last_id: Optional[int] = Query(None, description="last id (for preact)"),
        limit: int = Query(20, description="количество записей на страницу"),
        session: AsyncSession = Depends(get_db),
    ):
        """постраничный поиск со смещением по keyset"""
        service = self.service
        search_result = await service.search_items_keyset(
            request, search_str, limit, last_id, session
        )
        return search_result


class SearchCHRouter:
    """
    ставить перед BaseRouter
    mixin for base router. not for one alone using
    thus it have follows:
    self.model = model
    self.repo = get_repo(model)
    self.service: TService = get_service(model)
    1. initial mass load
    2. single update
    3. search request
    """

    router: APIRouter
    model: ModelType
    service: SearchCHService

    search_field = "search_content"

    def setup_routes(self):

        self.router.add_api_route(
            "/ch_search/init",
            self.init_insert,
            methods=["GET"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/ch_search/search",
            self.search_fuzzy,
            methods=["GET"],
            openapi_extra={"x-request-schema": None},
        )

        # ---ниже подтягиваются остальные маршруты из базового роутера---
        next_method = getattr(super(), "setup_routes", None)
        if next_method:
            next_method()

    async def init_insert(
        self,
        request: Request,
        # ch_repo_factory=Depends(get_clickhouse_repository_factory),
        session: AsyncSession = Depends(get_db),
    ):
        """
        инициирует поиск по инвертированному индексу:
        создает таблицу в clickhouse,
        создает инвертированный индекс
        заполняет таблицу данными.
        ПРОСТО ТАК НЕ ТЫКАТЬ - ВЫПОЛНЯТЬ ОДИН РАЗ

        """
        model = self.model
        result = await self.service.init_insert(request, session)
        return {"total_count": result}

    async def search_fuzzy(
        self,
        request: Request,
        search: str = Query(..., description="поисковый запрос, допускаются опечатки"),
        ch_repo_factory=Depends(get_clickhouse_repository_factory),
        # session: AsyncSession = Depends(get_db),
        limit: int = 10,
    ) -> List[int]:
        """
        для тестирования - возвращает ранжированный список ids - только для проверки
        """
        model = self.model
        service: SearchCHService = self.service
        result = await service.search_fuzzy(request, search, limit)
        return result
