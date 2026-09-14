# app.core.routers.translate_router.py
"""
роутеры перевода/генерации текстов
"""

from typing import List

from fastapi import APIRouter, BackgroundTasks, Depends, Form
from loguru import logger
from starlette.requests import Request

from app.core.enum import Languages, Preset, Prompts, Writers
from app.core.routers.base import TService
from app.core.schemas.translate_schema import TranslateInput
from app.core.services.translate_service import TranslationService
from app.core.types import ModelType
from app.dependencies import get_translation_service


class TranslateRouter:
    router: APIRouter
    model: ModelType
    service: TService
    translation_service: TranslationService = (Depends(get_translation_service),)

    def setup_routes(self):
        """
        Маршруты из миксина
        добавить префикс что бы не пересекались пути со стандартными путями
        """
        self.router.add_api_route(
            "/translate/test",
            self.test_translate,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )

        # добавление остальных роутов
        next_method = getattr(super(), "setup_routes", None)
        if next_method:
            next_method()

    async def test_translate(
        self,
        request: Request,
        background_tasks: BackgroundTasks,
        original: str = Form(..., description="Текст для перевода."),
        system_prompt: List[Prompts] = Form(
            ..., descrition="для выбора нескольких значений используй Alt"
        ),
        user_prompt: List[Writers] = Form(
            ..., descrition="для выбора нескольких значений используй Alt"
        ),
        params: List[Preset] = Form(
            ..., descrition="для выбора нескольких значений используй Alt"
        ),
        lang: Languages = Form(..., description="Язык перевода"),
    ) -> dict:
        """
        тестирование функций перевода
        author
        """
        s = (original, system_prompt, user_prompt, params, lang)
        for x in s:
            logger.warning(f'{x}, {type(x)}')
        return {'result': True}
        system_prompt = [item for item in system_prompt]
        user_prompt = [item for item in user_prompt]
        params = [item for item in params]
        lang = [item for item in lang]
        
        validated_data = TranslateInput(
            original=original,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            params=params,
            lang=lang.value,
        )
        return validated_data.model_dump()
