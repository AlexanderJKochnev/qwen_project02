# app.core.routers.translate_router.py
"""
роутеры перевода/генерации текстов
"""

from fastapi import APIRouter, BackgroundTasks, Depends, Form
from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.enum import Languages, Preset, Prompts, Writers
from app.core.routers.base import TService
from app.core.schemas.translate_schema import (
    LanguagePair,
    Prompt,
    TranslateInput,
    VLLMInputSchema,
)
from app.core.services.translate_service import TranslateService
from app.core.types import ModelType
from app.dependencies import get_openai_client


class TranslateRouter:
    router: APIRouter
    model: ModelType
    service: TService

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
        category: str = Form(..., description="Категория напитка"),
        system_prompt: Prompts = Form(
            ..., descrition="для выбора нескольких значений используй Alt"
        ),
        user_prompt: Writers = Form(
            ..., descrition="для выбора нескольких значений используй Alt"
        ),
        params: Preset = Form(
            ..., descrition="для выбора нескольких значений используй Alt"
        ),
        # original_lang: Languages = Form(..., description="Язык оригинала"),
        destin_lang: Languages = Form(..., description="Язык перевода"),
        sesson: AsyncSession = Depends(get_db),
        openai_client: AsyncOpenAI = Depends(get_openai_client),
    ) -> VLLMInputSchema:
        """
        тестирование функций перевода
        author
        """
        origin_lang = Languages["English"]  # default value for example
        language = LanguagePair(origin_lang=origin_lang, destin_lang=destin_lang)
        prompt = Prompt(system_prompt=system_prompt, user_prompt=user_prompt)

        validated_data = TranslateInput(
            original=original,
            prompts=[prompt],
            language=language,
            params=params,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            drink=category,
        )
        translate_service = TranslateService
        result = await translate_service.single_translate(
            validated_data, sesson, openai_client, request, background_tasks
        )
        return result  # validated_data.model_dump(mode="json")
