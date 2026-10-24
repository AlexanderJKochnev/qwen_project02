# app/support/drink/router.py
import json

from fastapi import BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.routers.base import BaseRouter
from app.core.routers.laya_router import LayaRouter
from app.core.routers.translate_router import TranslateRouter
from app.core.services.array_service import ArrayService

# from app.core.config.project_config import settings
from app.core.utils.exception_handler import ValidationError_handler
from app.support.drink.drink_food_service import DrinkFoodService
from app.support.drink.model import Drink
from app.support.drink.schemas import (
    DrinkCreate,
    DrinkCreateRelation,
    DrinkFoodLinkUpdate,
    DrinkUpdate,
)

# from app.support.drink.service import DrinkService
# from app.support.drink.repository import DrinkRepository


class DrinkRouter(LayaRouter, TranslateRouter, BaseRouter):
    def __init__(self, prefix: str = "/drinks"):
        # self.read_api_schema = DrinkReadApi
        super().__init__(model=Drink, prefix=prefix, include_in_schema=True)

    def setup_routes(self):
        super().setup_routes()
        # то что ниже удалить - было нужно до relation
        self.router.add_api_route(
            "/{id}/foods",
            self.update_drink_foods,
            methods=["PATCH"],
            openapi_extra={"x-request-schema": DrinkFoodLinkUpdate.__name__},
        )
        # self.router.add_api_route("/{id}/api", self.get_one_api, methods=['GET'],
        #                           # response_model=self.read_api_schema,
        #                           response_model=self.read_schema,
        #                           openapi_extra={'x-request-schema': None})  # переделать или тоже удалить item api
        # instead

    async def update_drink_foods(
        self,
        request: Request,
        id: int,
        data: DrinkFoodLinkUpdate,
        background_tasks: BackgroundTasks,
        session: AsyncSession = Depends(get_db),
    ):
        """обновление many to many"""
        service = DrinkFoodService
        await service.set_drink_foods(id, data.food_ids, session)
        return {"status": "success"}

    async def patch(
        self,
        request: Request,
        id: int,
        data: DrinkUpdate,
        background_tasks: BackgroundTasks,
        session: AsyncSession = Depends(get_db),
    ) -> dict:
        return await super().patch(request, id, data, background_tasks, session)

    async def create(
        self,
        request: Request,
        data: DrinkCreate,
        session: AsyncSession = Depends(get_db),
    ):
        """
        Создание одной записи
        """
        try:
            obj, created = await self.service.create(request, data, session)
            # result = await super().create(data, session)
            return obj
        except ValidationError as exc:
            ValidationError_handler(exc)
            detail = (
                f"ошибка создания записи {exc}, model = {self.model}, "
                f"create_schema = {self.create_schema}, "
                f"service = {self.service} ,"
                f"repository = {self.repo} ,"
                f"create_response_schema = {self.create_response_schema}"
            )
            print(detail)
        except Exception as e:
            detail = (
                f"ошибка создания записи {e}, model = {self.model}, "
                f"create_schema = {self.create_schema}, "
                f"service = {self.service} ,"
                f"repository = {self.repo}"
            )
            print(detail)
            raise HTTPException(status_code=500, detail=detail)

    # DrinkCreateResponseSchema

    async def create_relation(
        self,
        request: Request,
        data: DrinkCreateRelation,
        session: AsyncSession = Depends(get_db),
    ):
        result = await super().create_relation(request, data, session)
        return result

    async def create_relation_image(
        self,
        request: Request,
        data: str = Form(..., description="JSON string of DrinkCreateRelation"),
        file: UploadFile = File(...),
        session: AsyncSession = Depends(get_db),
        image_service: ArrayService = Depends(),
    ):
        """
        Создание одной записи с зависимостями - если в таблице есть зависимости
        они будут рекурсивно найдены в связанных таблицах (или добавлены при отсутсвии),
        кроме того будет добавлено изображение
        """
        try:
            data_dict = json.loads(data)
            drink_data = DrinkCreateRelation(**data_dict)
        except json.JSONDecodeError as e:
            raise HTTPException(status_code=422, detail=f"Invalid JSON: {e}")
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=e.errors())
        # content = await file.read()
        image_id, image_path = await image_service.upload_image(
            file, description=drink_data.title
        )
        drink_data.image_path = image_path
        result = await super().create_relation(request, drink_data, session)
        return result

    async def get_one_api(
        self, request: Request, id: int, session: AsyncSession = Depends(get_db)
    ):
        """
        Получение одной записи по ID
        """
        obj = await self.service.get_by_id(request, id, session)
        return obj  # self.read_schema.model_validate(obj)
