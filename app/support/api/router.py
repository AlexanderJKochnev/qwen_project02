# app/support/api/router.py
from datetime import datetime, timezone
from typing import List

from dateutil.relativedelta import relativedelta
from fastapi import Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_api_user

# from app.mongodb import router as mongorouter
from app.core.config.database.db_async import get_db
from app.core.config.project_config import get_paging, settings
from app.core.schemas.base import PaginatedResponse
from app.core.utils.common_utils import back_to_the_future, delta_data

# from app.core.utils.io_utils import ResponseStreaming
# from app.core.services.seaweed_service import SeaweedsService
# from app.core.utils.io_utils import ResponseStreaming
from app.core.utils.pydantic_utils import orresponse
from app.dependencies import get_clickhouse_repository_factory

# from app.support.item.schemas import ItemApi
from app.support.api.service import ApiService
from app.support.item.repository import ItemRepository

# from app.mongodb.models import FileListResponse
# from app.mongodb.service import ThumbnailImageService
from app.support.item.router import ItemRouter

delta = delta_data(settings.DATA_DELTA)
paging = get_paging


class ApiRouter(ItemRouter):
    """
    роутер для связи с приложением - не трогать ничего - выход неизменный
    endpoints:
    get
    get_all
    get_by_ids
    get_one


    """

    def __init__(self):
        super().__init__(prefix="/api", auth_dependency=get_current_api_user)
        self.paginated_response = PaginatedResponse[dict]
        self.nonpaginated_response = List[self.read_schema]
        # service = ApiService определяем в каждом методе использующем ApiService методы, иначе тормозит
        self.service = ApiService

    def setup_routes(self):
        # вывод записей постранично
        self.setup_route_adv("get", "get_all", "get_by_ids", "get_one")
        # self.setup_route_custom("/search_all_old", self.smart_search_all, "GET")
        self.setup_route_custom("/search_all", self.search_all, "GET")
        self.setup_route_custom("/search_by_ids_old", self.search_by_ids, "GET")
        self.setup_route_custom("/{id}", self.get_api, "GET")
        self.setup_route_custom("/image/{id}", self.get_image_by_id, "GET")
        self.setup_route_custom("/thumbnail/{id}", self.get_thumbnail_by_id, "GET")
        self.setup_route_custom("/insert_image", self.insert_image_by_id, "POST")
        self.setup_route_custom("/extend_image", self.extend_image_by_id, "POST")
        return
        self.router.add_api_route(
            "", self.get, methods=["GET"], openapi_extra={"x-request-schema": None}
        )
        # вывод всех записей CONTRACT
        self.router.add_api_route(
            "/all",
            self.get_all,
            methods=["GET"],
            response_model=List[dict],
            openapi_extra={"x-request-schema": None},
        )
        # поиск CONTRACT
        self.router.add_api_route(
            "/search_all",
            self.smart_search_all,
            methods=["GET"],
            openapi_extra={"x-request-schema": None},
        )
        # CONTRACT
        self.router.add_api_route(
            "/get_by_ids",
            self.search_by_ids,
            methods=["GET"],
            # response_model=List[dict],
            openapi_extra={"x-request-schema": None},
        )
        # CONTRACT
        self.router.add_api_route(
            "/{id}",
            self.get_api,
            methods=["GET"],
            # response_model=dict,
            openapi_extra={"x-request-schema": None},
        )
        # CONTRACT
        self.router.add_api_route(
            "/image/{id}",
            self.get_image_by_id,
            methods=["GET"],
            openapi_extra={"x-request-schema": None},
        )
        # NOT CONTRACT BUT JUST IN CASE
        self.router.add_api_route(
            "/thumbnail/{id}",
            self.get_thumbnail_by_id,
            methods=["GET"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/insert_image",
            self.insert_image_by_id,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/extend_image",
            self.extend_image_by_id,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )

    async def get_api(
        self, request: Request, id: int, session: AsyncSession = Depends(get_db)
    ) -> dict:
        """
        Получение одной записи по id. !
        """
        service = ApiService
        result = await service.get_item_api_view(request, id, session)
        # response = result.model_dump(exclude_none=True, exclude_unset=True)
        # validate_result = ItemApi.model_validate(result)
        # print('==========================')
        return orresponse(result)
        # return result

    async def get_all(
        self,
        request: Request,
        after_date: datetime = Query(
            (datetime.now(timezone.utc) - relativedelta(years=2)).isoformat(),
            description="Дата в формате ISO 8601 (например, 2024-01-01T00:00:00Z)",
        ),
        session: AsyncSession = Depends(get_db),
        limit: int = 20,
    ):
        """
        Получение всех записей одним списком после указанной даты.
        Может быть очень тяжелым запросом
        """
        try:
            after_date = back_to_the_future(after_date)
            service = ApiService
            result = await service.get_list_api_view(request, after_date, session)
            return orresponse(result)
            # return result

        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Internal server error. {e}",
            )

    async def get(
        self,
        request: Request,
        after_date: datetime = Query(
            delta,
            description="Дата в формате ISO 8601 (например, 2024-01-01T00:00:00Z)",
        ),
        page: int = Query(1, ge=1),
        page_size: int = Query(
            paging.get("def", 20), ge=paging.get("min", 1), le=paging.get("max", 1000)
        ),
        session: AsyncSession = Depends(get_db),
    ):
        """
        Получение постранично всех записей после заданной даты.
        """
        # print(f"📥 GET request for {self.model.__name__} from")
        service = ApiService
        after_date = back_to_the_future(after_date)
        response = await service.get_list_api_view_page(
            request, after_date, page, page_size, session
        )
        # result = self.paginated_response(**response)
        return orresponse(response)

    async def search_by_ids(
        self,
        request: Request,
        ids: str = Query(
            None,
            description="список ids через запятую в требуемом порядке ",
        ),
        session: AsyncSession = Depends(get_db),
    ):
        """
        Получение записей по ids.
        Может быть очень тяжелым запросом
        """
        try:
            service = ApiService
            print(f'==============={ids=}============={type(ids)=}')
            result = await service.get_list_api_view_ids(request, ids, session)
            return orresponse(result)
        except Exception as e:
            raise HTTPException(status_code=500, detail=e)

    async def smart_search_all(
        self,
        request: Request,
        search: str = Query(None, description="Поисковый запрос"),
        session: AsyncSession = Depends(get_db),
        limit: int = 20,
        # ch_repo_factory=Depends(get_clickhouse_repository_factory),
    ):
        """
        поисковый запрос c ранжированием
        результат должен выдавать список словарей отражированный по релевантности
        """
        try:
            service = ApiService
            response = await service.execute_smart_search(
                request, search, session, limit  # ch_repo_factory,
            )
            return orresponse(response)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"{e}")
