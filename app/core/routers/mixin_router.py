# app.core.routers.mixin_router.py
"""
mixins routers = добавлять после BaseRouter
ItemRouter(BaseRouter, MixinRouter)
"""

from typing import Any, Dict

from fastapi import APIRouter, Depends, File, Path, Query, UploadFile
from fastapi import Response
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.config.database.seaweed_async import SeaweedFSManager
from app.core.config.project_config import settings
from app.core.repositories.clickhouse_repository import ClickHouseRepositoryFactory
from app.core.routers.base import TService
from app.core.services.array_service import ArrayService

# from app.core.services.chimera_service import ChimeraService
from app.core.types import ModelType
from app.core.utils.io_utils import ResponseStreaming
from app.dependencies import get_clickhouse_repository_factory, get_swfs


class ArrayRouter:
    """
    эндпойнты для обработки полей с массивами
    """

    router: APIRouter
    model: ModelType
    service: TService
    arrayName: str = settings.IMAGE_FIELD  # 'seaweed_fids'  # default value.

    def setup_routes(self):
        """Маршруты из миксина"""
        # self.router.add_api_route("/mixin", self.mixin_endpoint, methods=["GET"],
        #                           openapi_extra={'x-request-schema': None})
        # Позволяет безопасно замыкать цепочку или вызывать другие миксины.
        # пути без параметров сверху super, c параметрами под супер
        self.router.add_api_route(
            "/array/get/{id}",
            self.get_array_by_id,
            methods=["GET"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/array/add/",
            self.add_to_array,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/array/del/{id}",
            self.clear_array_by_id,
            methods=["DELETE"],
            openapi_extra={"x-request-schema": None},
        )
        # --- ДОБАВЛЕННЫЕ МАРШРУТЫ ---
        self.router.add_api_route(
            "/array/add-first/",
            self.add_first_to_array,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/array/replace/",
            self.replace_array,
            methods=["PUT"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/array/del-by-index/",
            self.del_by_index_array,
            methods=["DELETE"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/array/swap/",
            self.swap_by_index_array,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/array/replace-by-index/",
            self.replace_by_index_array,
            methods=["PUT"],
            openapi_extra={"x-request-schema": None},
        )
        # -----------------------------------------------------------------------------------------

        next_method = getattr(super(), "setup_routes", None)
        if next_method:
            next_method()

    async def get_array_by_id(
        self,
        request: Request,
        id: int = Path(..., description="id записи"),
        session: AsyncSession = Depends(get_db),
    ) -> Dict[str, Any]:
        service: ArrayService = self.service
        arrayName = self.arrayName
        return await service.get_array_by_id(request, id, arrayName, session)

    async def add_to_array(
        self,
        request: Request,
        id: int = Query(..., description="id записи"),
        datas: str = Query(..., description='новые записи, разделенные "; "'),
        session: AsyncSession = Depends(get_db),
    ) -> Dict[str, Any]:
        """Добавление в конец списка"""
        service: ArrayService = self.service
        arrayName = self.arrayName
        if datas:
            new_elements = [d.strip() for d in datas.split(";")]
        else:
            new_elements = []
        return await service.add_to_array(request, id, new_elements, arrayName, session)

    async def clear_array_by_id(
        self,
        request: Request,
        id: int = Path(..., description="id записи"),
        session: AsyncSession = Depends(get_db),
    ) -> Dict[str, Any]:
        """удалениие элемента списка по индексу начиная с 0"""
        service: ArrayService = self.service
        arrayName = self.arrayName
        return await service.clear_array_by_id(request, id, arrayName, session)

    async def add_first_to_array(
        self,
        request: Request,
        id: int = Query(..., description="id записи"),
        datas: str = Query(..., description='новые записи, разделенные "; "'),
        session: AsyncSession = Depends(get_db),
    ) -> Dict[str, Any]:
        """добавление в начало списка"""
        service: ArrayService = self.service
        arrayName = self.arrayName
        if datas:
            new_elements = [d.strip() for d in datas.split(";")]
        else:
            new_elements = []
        return await service.add_first_to_array(
            request, id, new_elements, arrayName, session
        )

    # --- ДОБАВЛЕННЫЕ МЕТОДЫ (добавьте в конец класса ArrayRouter) ---

    async def replace_array(
        self,
        request: Request,
        id: int = Query(..., description="id записи"),
        datas: str = Query(
            ..., description='новые записи для полной замены, разделенные "; "'
        ),
        session: AsyncSession = Depends(get_db),
    ) -> Dict[str, Any]:
        """Замена всех элементов в массиве"""
        service: ArrayService = self.service
        arrayName = self.arrayName
        if datas:
            new_elements = [d.strip() for d in datas.split(";")]
        else:
            new_elements = []
        return await service.replace_array(
            request, id, new_elements, arrayName, session
        )

    async def del_by_index_array(
        self,
        request: Request,
        id: int = Query(..., description="id записи"),
        pos: int = Query(..., description="индекс удаляемого элемента"),
        block: int = Query(2, description="длина удаляемого блока"),
        session: AsyncSession = Depends(get_db),
    ) -> Dict[str, Any]:
        """Удаление элемента по индексу"""
        service: ArrayService = self.service
        arrayName = self.arrayName
        return await service.del_by_index_array(
            request, id, pos, arrayName, session, block
        )

    async def swap_by_index_array(
        self,
        request: Request,
        id: int = Query(..., description="id записи"),
        pos1: int = Query(..., description="индекс первого элемента"),
        pos2: int = Query(..., description="индекс второго элемента"),
        block: int = Query(2, description="длина удаляемого блока"),
        session: AsyncSession = Depends(get_db),
    ) -> Dict[str, Any]:
        """Поменять два элемента местами"""
        service: ArrayService = self.service
        arrayName = self.arrayName
        return await service.swap_by_index_array(
            request, id, pos1, pos2, arrayName, session, block
        )

    async def replace_by_index_array(
        self,
        request: Request,
        id: int = Query(..., description="id записи"),
        pos: int = Query(..., description="индекс изменяемого элемента"),
        newdata: str = Query(..., description="новое значение элемента"),
        session: AsyncSession = Depends(get_db),
    ) -> Dict[str, Any]:
        """Замена элемента по индексу на новые данные"""
        service: ArrayService = self.service
        arrayName = self.arrayName
        return await service.replace_by_index_array(
            request, id, pos, newdata, arrayName, session
        )


class ChimeraRouter:
    """
    seaweeds & array endpoints
    0. add images for record
    1. get list of id: fids, thumbnail_fids
    2. get image by id
    3. delete image fids from record
    4. prune seaweed/click from free image
    parent router attr:
    model
    service
    """

    router: APIRouter
    model: ModelType
    service: TService

    def setup_routes(self):
        """
        Маршруты из миксина
        добавить префикс что бы не пересекались пути со стандартными путями
        """
        self.router.add_api_route(
            "/ch/test",
            self.test_image_processing,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        """ добавлять через self.setup_route_custom("/upload_image", self.convert_image_to_sea, "POST")
        self.router.add_api_route(
            "/ch/add_image",
            self.append_image_by_id,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/ch/create_image",
            self.save_approved_image_to_sea,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        """
        # добавление остальных роутов
        next_method = getattr(super(), "setup_routes", None)
        if next_method:
            next_method()

    async def test_image_processing(
        self,
        file: UploadFile = File(..., description="файл изображения"),
        full: bool = Query(True, description="True: full, False: thumb"),
    ):
        """
        тестирование изображения
        """
        content: bytes = await file.read()
        response = await self.service.image_processing(content)
        if full:
            img = response[0]
        else:
            img = response[1]
        return ResponseStreaming(img)

    async def append_image_by_id(
        self,
        id: int = Query(..., description="id записи в которую добавляется изображение"),
        file: UploadFile = File(..., description="файл изображения"),
        full: bool = Query(True, description="True: full, False: thumb"),
        repo_factory: ClickHouseRepositoryFactory = Depends(
            get_clickhouse_repository_factory
        ),
        fs_manager: SeaweedFSManager = Depends(get_swfs),
        session: AsyncSession = Depends(get_db),
    ):
        """
        НЕ ИСПОЛЬЗУЕТСЯ
        получает, обрабаывает и сохраняет изображение в базу данных и в запись в начало
        tag картинки по __repr__ основной записи
        на входе id,  UploadFile
        на выходе возвращает картинку или thumbnail
        """
        result: dict = await self.service.append_image_by_id(
            id, file, repo_factory, fs_manager, session
        )
        return ResponseStreaming(result.get("content"))

    async def insert_image_by_id(
        self,
        id: int = Query(..., description="id записи в которую добавляется изображение"),
        file: UploadFile = File(..., description="файл изображения"),
        repo_factory: ClickHouseRepositoryFactory = Depends(
            get_clickhouse_repository_factory
        ),
        fs_manager: SeaweedFSManager = Depends(get_swfs),
        session: AsyncSession = Depends(get_db),
    ):
        """
        принимает id UpoadFile
        обрабатывает и сохраняет в начале (ставит дефолтной)
        tag картинки по __repr__ основной записи
        """
        result: dict = await self.service.append_image_by_id(
            id,
            file,
            repo_factory,
            fs_manager,
            session,
            extend=False,
        )
        logger.info(f"{result.get('fid')=}, {result.get('fid_thumbnail')=}")
        return ResponseStreaming(result.get("content"))

    async def extend_image_by_id(
        self,
        id: int = Query(..., description="id записи в которую добавляется изображение"),
        file: UploadFile = File(..., description="файл изображения"),
        repo_factory: ClickHouseRepositoryFactory = Depends(
            get_clickhouse_repository_factory
        ),
        fs_manager: SeaweedFSManager = Depends(get_swfs),
        session: AsyncSession = Depends(get_db),
    ):
        """
        принимает id UpoadFile
        обрабатывает и сохраняет в конце списка изображений (сток)
        tag картинки по __repr__ основной записи
        """
        result: dict = await self.service.append_image_by_id(
            id,
            file,
            repo_factory,
            fs_manager,
            session,
            extend=True,
        )
        logger.info(f"{result.get('fid')=}, {result.get('fid_thumbnail')=}")
        return ResponseStreaming(result.get("content"))

    async def convert_image_to_sea(
        self,
        repo_factory: ClickHouseRepositoryFactory = Depends(
            get_clickhouse_repository_factory
        ),
        tag: str = Query(..., description="наименовение"),
        file: UploadFile = File(..., description="файл изображения"),
        id: str | None = None,
        fs_manager: SeaweedFSManager = Depends(get_swfs),
        session: AsyncSession = Depends(get_db),
        save: bool = False,  # для web возможность сохранить - также это признак мобильного приложения
        byte_only: bool = True,  # возвращает совместимый с mobile формат
        approved: bool = False,  # для web возможность сразу записать проверенную картинку
    ):
        """
        используется в мобильном приложении
        получает изображение / обрабатывает / проверяеm наличие в базе данных
        если save = False - просто возвращает результат
        если  save = True - сохраняет в базу данных
            если approved = False -add watermark | ?
            если id is not None: записывает fid / fid_thumb в items
        применяется также в мобильном приложении в следующем pipeline
        1. фото
        2. отправка на обработку save_image_to_sea (без сохранение)
        3. получение результата/оценка/при положительной оценке:
        4. отправка на сохранение в базе данных save_approved_image_to_sea (тот же сервис без обработки но с
        сохранением
        """
        logger.warning(f"{tag=}, {id=}")
        if id and isinstance(id, str):
            id = int(str)

        result: dict = await self.service.append_image_by_id(
            id,
            file,
            repo_factory,
            fs_manager,
            session,
            False,  # extend False - запись первой картинкой
            save,
            approved,
            tag,
        )
        content: bytes = result.get("content")
        image_hash: str = f"{result.get('image_hash')}"
        if byte_only:
            return Response(
                content=content,
                media_type="image/webp",
                headers={"X-Image-Hash": image_hash},
            )
        return ResponseStreaming(result.get("content"))

    async def save_approved_image_to_sea(
        self,
        image_hash: str,
        fs_manager: SeaweedFSManager = Depends(get_swfs),
        repo_factory: ClickHouseRepositoryFactory = Depends(
            get_clickhouse_repository_factory
        ),
    ):
        """
        получает изображение и сохраняет в базе данных
        детально описание см. в аннотации к convert_image_to_sea
        """
        logger.critical(f"save_approved_to_sea: {image_hash}")
        content: dict = await self.service.save_approved_image_to_sea(
            image_hash, repo_factory, fs_manager
        )
        logger.warning(f"{content=}")
        return content
        # return Response(content=content, media_type="image/webp")
        # return ResponseStreaming(result.get("content"))
