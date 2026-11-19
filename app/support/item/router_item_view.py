# app/support/item/router_item_view.py
"""
роутер для ListView и DetailView для модели Item
выводит плоские словари с локализованными полями
по языкам
"""

import json
from decimal import Decimal
from typing import List, Optional, Union

from fastapi import (
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Path,
    Query,
    Request,
    UploadFile,
)
from loguru import logger  # NOQA: F401
from openai import AsyncOpenAI
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_active_user_or_internal
from app.core.config.database.db_async import get_db
from app.core.config.database.seaweed_async import SeaweedFSManager
from app.core.repositories.clickhouse_repository import ClickHouseRepositoryFactory
from app.core.schemas.base import PaginatedResponse
from app.core.services.array_service import ArrayService
from app.core.services.splade_search_service import (
    InvertedSparseSearch,
)
from app.core.utils.io_utils import ResponseStreaming
from app.core.utils.pydantic_utils import orresponse
from app.dependencies import (
    get_clickhouse_repository_factory,
    get_openai_client,
    get_swfs,
)
from app.support.item.schemas import ItemListView, ItemUpdatePreact
from app.support.item.service import ItemService


class ItemViewRouter:
    def __init__(
        self,
        prefix: str = "/items_view",
        tags: List[str] = None,
    ):
        from fastapi import APIRouter

        self.prefix = prefix
        self.tags = tags or ["items_view"]
        # self.router = APIRouter()
        self.router = APIRouter(dependencies=[Depends(get_active_user_or_internal)])
        self.service = ItemService
        self.paginated_response = PaginatedResponse[ItemListView]
        self.setup_routes()

    def setup_routes(self):
        # 0. Обнодение drink-items данными из preact
        self.router.add_api_route(
            "/update_item_drink/{id}",
            self.update_item_drinS,
            methods=["PATCH"],
            tags=self.tags,
            summary="ОБНОВЛЕНИЕ item+drink из PREACT",  # response_model=ItemCreateResponseSchema,
            openapi_extra={"x-request-schema": None},
        )
        """Настройка маршрутов для ListView и DetailView"""
        # 1. Маршрут для получения списка элементов без пагинации
        self.router.add_api_route(
            "/list/{lang}",
            self.get_list,
            methods=["GET"],
            tags=self.tags,
            summary="Получение списка элементов Items с локализацией",
            openapi_extra={"x-request-schema": None},
        )

        # 2. Маршрут для получения списка элементов с пагинацией
        self.router.add_api_route(
            "/list_paginated/{lang}",
            self.get_list_paginated,
            methods=["GET"],
            # response_model=PaginatedResponse[ItemListView],
            tags=self.tags,
            summary="Получить список элементов Items с пагинацией и локализацией",
            openapi_extra={"x-request-schema": None},
        )

        # 3. Маршрут для получения одного элемента по id с локализацией
        self.router.add_api_route(
            "/detail/{lang}/{id}",
            self.get_detail,
            methods=["GET"],
            # response_model=ItemDetailView,
            tags=self.tags,
            summary="Получить детальную информацию по элементу Items с локализацией",
            openapi_extra={"x-request-schema": None},
        )

        # 4. Маршрут для поиска элементов с использованием FTS НЕ ИСПОЛЬЗУЕТСЯ. just fo fun
        self.router.add_api_route(
            "/search_smartX",
            self.search_smartx,
            methods=["GET"],
            # response_model=PaginatedResponse[ItemListView],
            tags=self.tags,
            summary="Поиск элементов по разреженному индексу с тестовтой инфлормацие",
            openapi_extra={"x-request-schema": None},
        )
        # 4.1. Маршрут для поиска с использованием разреженного индекса TEST
        self.router.add_api_route(
            "/search_smart",
            self.search_smart,
            methods=["GET"],
            # response_model=PaginatedResponse[ItemListView],
            tags=self.tags,
            summary="Поиск элементов по разреженному индексу",
            openapi_extra={"x-request-schema": None},
        )
        # 5. Маршрут для поиска элементов с использование FTS индекса
        self.router.add_api_route(
            "/search_smart_page/{lang}",
            self.search_smart_keyset,
            methods=["GET"],
            # response_model=PaginatedResponse[ItemListView],
            tags=self.tags,
            summary="Поиск элементов по hash index + word..",
            openapi_extra={"x-request-schema": None},
        )
        # 6. ДЛЯ ЗАГРУЗКИ В данных в PREACT_UPDATE
        self.router.add_api_route(
            "/preact/{id}",
            self.get_one,
            methods=["GET"],
            # response_model=ItemReadPreactForUpdate,
            tags=self.tags,
            summary="Получить детальную информацию по элементу со всеми локализациями - ДЛЯ ЗАГРУЗКИ В PREACT_UPDATE",
            openapi_extra={"x-request-schema": None},
        )
        # 7. Обновление индекса
        self.router.add_api_route(
            "/reindexation",
            self.fill_index,
            methods=["GET"],
            tags=self.tags,
            summary="повторная индексация !",
            openapi_extra={"x-request-schema": None},
        )
        # 8. добавление изображения в запись
        self.router.add_api_route(
            "/image_add/{id}",
            self.add_image_by_fid,
            methods=["PATCH"],
            tags=self.tags,
            summary="добавление изображения из базы данных",
            openapi_extra={"x-request-schema": None},
        )

    async def get_one(
        self,
        id: int,
        # translation: Annotated[Callable, Depends(get_translator_func)],
        session: AsyncSession = Depends(get_db),
    ):
        """
        Получение одной записи по ID
        используется для загрузки данных в preact for update
        сюда вставляетсяя перевод
        """
        # repo = ItemRepository
        item_dict = await self.service.get_one(id, session)
        logger.warning("hi")
        # item_py = ItemReadPreactForUpdate.validate(item_dict)
        # item_dict = item_py.model_dump(exclude_unset=False, exclude_none=False)
        translated_dict = item_dict  # await translation(item_dict)
        return translated_dict

    async def get_list(
        self,
        request: Request,
        lang: str = Path(..., description="Язык локализации"),
        session: AsyncSession = Depends(get_db),
        limit: int = 20,
    ):
        """Получить список элементов с локализацией"""

        result = await self.service.get_list_view(request, lang, session, limit)
        return orresponse(result)
        # return result

    async def get_list_paginated(
        self,
        request: Request,
        lang: str = Path(..., description="Язык локализации"),
        page: int = Query(1, ge=1, description="Номер страницы"),
        page_size: int = Query(20, ge=1, le=100, description="Размер страницы"),
        session: AsyncSession = Depends(get_db),
    ):
        """Получить список элементов с пагинацией и локализацией"""
        result = await self.service.get_list_view_page(
            request, page, page_size, session, lang
        )
        return orresponse(result)

    async def get_detail(
        self,
        request: Request,
        lang: str = Path(..., description="Язык локализации"),
        id: int = Path(..., description="ID элемента"),
        session: AsyncSession = Depends(get_db),
    ):
        """
        Получить детальную информацию по элементу с локализацией
        используется в PREACT
        ItemService.get_detail_view -> ItemRepository.get_detail_view -> app.core.utils.alchemy_utils.transform
        """
        item = await self.service.get_detail_view(request, lang, id, session)
        if not item:
            raise HTTPException(status_code=404, detail=f"Item with id {id} not found")
        # Create ItemDetailView instance
        # result = ItemDetailView.validate(item)
        return item

    async def fill_index(
        self,
        session: AsyncSession = Depends(get_db),
    ):
        """
        ПОЛНАЯ переиндексацимя заполнения индекса в background! (подумай! можжет быть ну его?) результат см в логах
        """
        # await self.service.run_reindex_worker(DatabaseManager.session_maker, force_all,
        # background_tasks=background_tasks)
        try:
            # logger.info("===fill_index===")
            # await self.service.reindexation(session)
            return {
                "result": "Reindexation is closed ! started in backgound tasks. see results in worker logs"
            }
        except Exception as e:
            logger.error(f"fill_index.error: {e}")

    async def search_smartx(
        self,
        request: Request,
        openai_client: AsyncOpenAI = Depends(get_openai_client),
        query: str = Query(
            None,
            description="Поисковый запрос тест"
            "(при отсутствии значения - выдает все записи?)",
        ),
        limit: int = Query(20, description="лимимт поиска"),
        top_n_tokens: int = Query(20, description="top n токенов"),
        min_token_weight: float = Query(
            0.5, description="минимальный вес значимого токена"
        ),
    ):
        # service = AsyncSparseVectorStore(ch_manager.client, sparse_client)
        service = InvertedSparseSearch
        # service = InvertedSparseSearch(ch_manager.client, sparse_client)
        result = await service.search(openai_client, query, limit, top_n_tokens)
        return orresponse(result)
        result = await self.service.splade_search_ids(
            openai_client, query, limit, top_n_tokens, min_token_weight
        )
        return orresponse(result)

    async def search_smart(
        self,
        request: Request,
        openai_client: AsyncOpenAI = Depends(get_openai_client),
        query: str = Query(
            None,
            description="Поисковый запрос тест" "",
        ),
        lang: str = Query(..., description="Язык локализации"),
        limit: int = Query(20, description="лимит поиска"),
        top_n_tokens: int = Query(20, description="top n токенов"),
        min_token_weight: float = Query(
            0.5, description="минимальный вес значимого токена"
        ),
        session: AsyncSession = Depends(get_db),
    ):
        result = await self.service.execute_smart_search(
            request,
            openai_client,
            query,
            limit,
            top_n_tokens,
            min_token_weight,
            session,
            lang,
        )
        return orresponse(result)

    async def search_smart_keyset(
        self,
        request: Request,
        lang: str = Path(..., description="Язык локализации"),
        search_str: str = Query(
            None,
            description="Поисковый запрос "
            "(при отсутствии значения - выдает все записи)",
        ),
        last_score: Optional[Union[Decimal, str, float]] = Query(
            None, description="заглушка для " "совместимости"
        ),
        last_id: Optional[int] = Query(None, description="last id (for preact)"),
        limit: int = Query(20, description="количество записей на страницу"),
        boost: float = Query(15.0, description="заглушка"),
        session: AsyncSession = Depends(get_db),
    ):
        """
        USED ONLY FOR ITEMS_PREACT! IT IS VERY IMPORTANT! FTS SEARCH!
        ItemService.execute_smart_search_page -> app.core.utils.alchemy_utils.transform_list_view
        """
        result = await self.service.execute_smart_search_page(
            request, lang, search_str, session, limit, last_score, last_id
        )
        return result

    async def update_item_drinS(
        self,
        request: Request,
        id: int,
        background_tasks: BackgroundTasks,
        data: str = Form(..., description="JSON string of ItemUpdatePreact"),
        file: UploadFile = File(None),
        session: AsyncSession = Depends(get_db),
        image_service: ArrayService = Depends(),
    ):  # ItemCreateResponseSchema:
        """
        ЭТОТ МЕТОД ОСНОВНОЙ! update_item_drink в item.router.py ОТСТАЕТ И НЕ ИСПОЛЬЗУЕТСЯ
        Обновление записи Item & Drink и всеми связями PREACT
        Принимает JSON строку и файл изображения
        Валидирует схемой ItemUpdatePreact - НЕ СОГЛАСОВАНА С data
        Обновляет или создает Drink в зависимости от drink_action
        data:
        {
            'alc': 13.5,
            'subcategory_id': 6,
            'title': 'Meursault-Charmes 2008',
            'title_ru': 'Meursault-Charmes 2008',
            'subtitle': 'Domaine Antonin Guyon ',
            'subtitle_ru': 'Domaine Antonin Guyon ',
            'description': 'Оn the palate there is a wonderful balance of brightness and a seductive length with flavors of white peach, pineapple and citrus. ',
            'description_ru': 'Во вкусе есть прекрасный баланс яркости и соблазнительной продолжительности с ароматами белого персика, ананаса и цитрусовых.',
            'source_id': 1,
            'producer_id': 1364,
            'vintageconfig_id': 2,
            'classification_id': 9,
            'designation_id': 3,
            'site_id': 13,
            'parcel_id': 5,
            'lwin': '1249622',
            'display_name': 'Domaine Antonin Guyon, Meursault Premier Cru, Charmes Dessus',
            'vol': 0.75,
            'image_id': '68e7f8042dc65c2a1d0a3273', - здесь должен быть массив fids
            'count': 0,
            'id': 12
            }

        """
        try:
            data_dict = json.loads(data)
            logger.pretty(data_dict)
            return
            data_dict["drink_action"] = "update"

            # 0. обработка изображения.
            if image_id := data_dict.get("image_id"):
                pass
                # пока ничего не делаем (one-to-one) ДОДЕЛАТЬ!!!!!!!!!!!!
            else:
                if file:
                    image_tag, image_fid, content = await image_service.upload_image(
                        file, description=data_dict.get("title")
                    )
                    data_dict["image_id"] = image_dict.get("id")

            item_drink_data = ItemUpdatePreact(**data_dict)
            result = await self.service.update_item_drink(
                request, id, item_drink_data, background_tasks, session
            )
            if not result.get("success"):
                print(result, "ошибка обновления")
                raise HTTPException(
                    status_code=500, detail=result.get("message", "ошибка обновления")
                )
            return result.get("data")
        except json.JSONDecodeError as e:
            if file and image_dict:
                image_id = image_dict.get("id")
                await image_service.delete_image(image_id)
            raise HTTPException(status_code=422, detail=f"Invalid JSON: {e}")
        except ValidationError as exc:
            raise HTTPException(status_code=501, detail=exc)
        except Exception as e:
            if file and image_dict:
                image_id = image_dict.get("id")
                await image_service.delete_image(image_id)
            detail = f"{str(e)}, {data=}"
            print("4rd error", detail)
            raise HTTPException(status_code=500, detail=detail)

    async def add_image_by_fid(
        self,
        request: Request,
        id: int = Path(..., description="id записи"),
        fid: str = Query(..., description="fid изображения"),
        action: int = Query(
            ...,
            description="0: сделать основным, остальные затереть, "
            "1: сделать основным, остальные сдвинуть,"
            "2: записать в конец",
        ),
        session: AsyncSession = Depends(get_db),
        fs: SeaweedFSManager = Depends(get_swfs),
        click_repo_factory: ClickHouseRepositoryFactory = Depends(
            get_clickhouse_repository_factory
        ),
    ):
        """
        добавление нового изображения
            1. поиск fid_thumb by fid
            2. действие в зависимости от action
            action: 0: стереть все существующие поставит первым
                    1: поставить первым - остальные сдвинуть
                    2: поставить в конец
        """
        click_repo = click_repo_factory.for_table("images_metadata")
        image_data: bytes = await self.service.add_image_by_fid(
            request, id, fid, action, session, click_repo, fs
        )
        logger.warning(f"{len(image_data)=}")
        return ResponseStreaming(image_data)
