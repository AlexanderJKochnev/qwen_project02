# app.core.routers.translate_router.py
"""
роутеры перевода/генерации текстов
"""

from typing import Union

from fastapi import APIRouter, BackgroundTasks, Depends, Form
from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.enum import Languages, Preset, Prompts, TranslationFields, Writers
from app.core.schemas.translate_schema import (
    InputSchema,
    LanguagePair,
    NewInputSchema,
    SpellCheckerInputSchema,
    SystemMessage,
    TranslateInput,
    UserMessage,
)
from app.core.services.translate_service2 import (
    # SingleTranslateService,
    # TranslateAnalyzeService,
    TranslateService,
)
from app.core.types import ModelType
from app.core.utils.common_utils import jprint
from app.dependencies import get_openai_client


class TranslateRouter:
    router: APIRouter
    model: ModelType
    service: TranslateService

    def setup_routes(self):
        """
        Маршруты из миксина
        добавить префикс что бы не пересекались пути со стандартными путями
        """
        # used
        self.router.add_api_route(
            "/analyse/test2",
            self.test_translate_analyses2,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/analyse/bulk",
            self.run_translate_analyses,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/translate/test2",
            self.test_translate2,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/translate/test3",
            self.test_translate3,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/translate/bulk",
            self.run_translate_bulk,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/ahocorasik_grabber",
            self.run_ahocorasick_grabber,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/translate/simple",
            self.simple_translate,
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
        category: str = Form("wine", description="Категория напитка"),
        system_prompt: Prompts = Form(
            "M. F. K. Fisher",
            description="system prompt (автор)",
        ),
        user_prompt: Writers = Form(
            "Точный перевод",
            description="User prompt (задание что нужно сделать и правила)",
        ),
        params: Preset = Form(
            "cold",
            description="настройки (чем холоднее тем меньше свободы Ai (меньше фантазий)",
        ),
        # original_lang: Languages = Form(..., description="Язык оригинала"),
        destin_lang: Languages = Form(
            "Russian",
            description="Язык перевода (язык оригинала определяется автоматически)",
        ),
        session: AsyncSession = Depends(get_db),
        openai_client: AsyncOpenAI = Depends(get_openai_client),
    ) -> dict:
        """
        тестирование функций перевода
        author
        """
        origin_lang = Languages["English"]  # default value for example
        language = LanguagePair(origin_lang=origin_lang, destin_lang=destin_lang)
        # prompt = Prompt(system_prompt=system_prompt, user_prompt=user_prompt)

        validated_data = TranslateInput(
            original=original,
            # prompts=[prompt],
            language=language,
            params=params,
            system_prompt=SystemMessage(content=system_prompt.value),
            user_prompt=UserMessage(content=user_prompt.value),
            drink=category,
        )
        # translate_service = TranslateService
        """
        result = await translate_service.single_translate(
            validated_data, session, openai_client
        )
        return result
        """

    async def test_translate_analyses(
        self,
        id: int = Form(
            ..., description="id записи в Drink, перевод которой будет анализироваться"
        ),
        system_prompt: Prompts = Form(
            "GlossaryAnalyzer2", description="системный промпт"
        ),
        user_prompt: Writers = Form(
            "Анализ перевода2",
            description="User prompt (задание что нужно сделать и правила)",
        ),
        params: Preset = Form(
            "cold",
            description="настройки (чем холоднее тем меньше свободы Ai (меньше фантазий)",
        ),
        origin_lang: Languages = Form("English", description="Язык оригинала"),
        destin_lang: Languages = Form("Russian", description="Язык перевода"),
        session: AsyncSession = Depends(get_db),
        openai_client: AsyncOpenAI = Depends(get_openai_client),
    ):
        """
        анализ перевода:
        сравнивает оригинал и перевод, ищет трудные для перевода слова и выводит пары оригинал-перевод
        """
        language = LanguagePair(origin_lang=origin_lang, destin_lang=destin_lang)

        validated_data = InputSchema(
            language=language,
            params=params,
            system_prompt=SystemMessage(content=system_prompt.value),
            user_prompt=UserMessage(content=user_prompt.value),
        )
        """
        result = await self.service.analyse_translate(
            id, validated_data, session, openai_client
        )
        return result
        """

    async def run_ahocorasick_grabber(
        self,
        field_name: TranslationFields = Form(
            "description",
            description="Наименовение поля данные из которого будут использованы для поиска словарных статей",
        ),
        system_prompt: Prompts = Form(
            "GlossaryAnalyzer2", description="системный промпт"
        ),
        user_prompt: Writers = Form(
            "Анализ перевода2",
            description="User prompt (задание что нужно сделать и правила)",
        ),
        params: Preset = Form(
            "cold",
            description="настройки (чем холоднее тем меньше свободы Ai (меньше фантазий)",
        ),
        origin_lang: Languages = Form("English", description="Язык оригинала"),
        destin_lang: Languages = Form("Russian", description="Язык перевода"),
        session: AsyncSession = Depends(get_db),
        openai_client: AsyncOpenAI = Depends(get_openai_client),
    ):
        """
        анализ перевода:
        сравнивает оригинал и перевод, ищет трудные для перевода слова и выводит пары оригинал-перевод
        """
        langs = LanguagePair(origin_lang=origin_lang, destin_lang=destin_lang)
        data = NewInputSchema(
            langs=langs,
            system_prompt=system_prompt.value,
            user_prompt=user_prompt.value,
            proption=params.value,
            category="wine",
        )
        # service = TranslateAnalyzeService
        """
        result = await self.service.run_ahocorasick_grabber(
            session=session,
            field_name=field_name.value,
            data=data,
            openai_client=openai_client,
        )
        return result
        """

    # ---------- all above are garbage candidates -----------
    async def test_translate_analyses2(
        self,
        id: int = Form(
            ...,
            description="id записи, переводы которой будут анализироваться",
        ),
        system_prompt: Prompts = Form(
            "GlossaryAnalyzer2", description="системный промпт"
        ),
        user_prompt: Writers = Form(
            "Анализ перевода2",
            description="User prompt (задание что нужно сделать и правила)",
        ),
        params: Preset = Form(
            "cold",
            description="настройки (чем холоднее тем меньше свободы Ai (меньше фантазий)",
        ),
        origin_lang: Languages = Form("English", description="Язык оригинала"),
        destin_lang: Languages = Form("Russian", description="Язык перевода"),
        field_name: str = Form("description", description="Имя поля для обработки"),
        analyse: bool = Form(True, description="анализ или перевод"),
        session: AsyncSession = Depends(get_db),
        openai_client: AsyncOpenAI = Depends(get_openai_client),
    ):
        """
        анализ перевода:
        сравнивает оригинал и перевод, ищет трудные для перевода слова и выводит пары оригинал-перевод
        """
        # ids = [int(x) for x in sids.split(",") if x.strip().isdigit()]
        langs = LanguagePair(origin_lang=origin_lang, destin_lang=destin_lang)
        data = NewInputSchema(
            langs=langs,
            system_prompt=system_prompt.value,
            user_prompt=user_prompt.value,
            proption=params.value,
            category="wine",
        )
        # service = TranslateAnalyzeService
        result = await self.service.run_test_pg_vllm(
            id, data, session, openai_client, field_name, analyse
        )
        return result

    async def run_translate_analyses(
        self,
        system_prompt: Prompts = Form(
            "GlossaryAnalyzer2", description="системный промпт"
        ),
        user_prompt: Writers = Form(
            "Анализ перевода2",
            description="User prompt (задание что нужно сделать и правила)",
        ),
        params: Preset = Form(
            "cold",
            description="настройки (чем холоднее тем меньше свободы Ai (меньше фантазий)",
        ),
        origin_lang: Languages = Form("English", description="Язык оригинала"),
        destin_lang: Languages = Form("Russian", description="Язык перевода"),
        field_name: str = Form("description", description="Имя поля для обработки"),
        analyse: bool = Form(True, description="анализ или перевод"),
        session: AsyncSession = Depends(get_db),
        openai_client: AsyncOpenAI = Depends(get_openai_client),
    ):
        """
        анализ перевода:
        сравнивает оригинал и перевод, ищет трудные для перевода слова и выводит пары оригинал-перевод
        """
        # ids = [int(x) for x in sids.split(",") if x.strip().isdigit()]
        langs = LanguagePair(origin_lang=origin_lang, destin_lang=destin_lang)
        data = NewInputSchema(
            langs=langs,
            system_prompt=system_prompt.value,
            user_prompt=user_prompt.value,
            proption=params.value,
            category="wine",
        )
        # service = TranslateAnalyzeService
        result = await self.service.run_pg_vllm(
            data=data,
            # session=session,
            # openai_client=openai_client,
            field_name="description",
            task=1,
        )
        return result

    # ------ TRANSLATE ------
    async def test_translate2(
        self,
        id: int = Form(
            ...,
            description="id записи для перевода",
        ),
        system_prompt: Prompts = Form(
            "M. F. K. Fisher", description="системный промпт"
        ),
        user_prompt: Writers = Form(
            "Точный перевод",
            description="User prompt (задание что нужно сделать и правила)",
        ),
        params: Preset = Form(
            "cold",
            description="настройки (чем холоднее тем меньше свободы Ai (меньше фантазий)",
        ),
        origin_lang: Languages = Form("English", description="Язык оригинала"),
        destin_lang: Languages = Form("Russian", description="Язык перевода"),
        field_name: str = Form("description", description="Имя поля для обработки"),
        analyse: bool = Form(
            False, description="анализ или перевод - используй дефолтное значение"
        ),
        session: AsyncSession = Depends(get_db),
        openai_client: AsyncOpenAI = Depends(get_openai_client),
    ):
        """
        тестовый перевод:
        """
        langs = LanguagePair(origin_lang=origin_lang, destin_lang=destin_lang)
        data = NewInputSchema(
            langs=langs,
            system_prompt=system_prompt.value,
            user_prompt=user_prompt.value,
            proption=params.value,
            category="wine",  # !!!
        )
        # service = TranslateAnalyzeService
        result = await self.service.run_test_translate_vllm(
            id, data, session, openai_client, field_name, analyse
        )
        return result

    async def test_translate3(
        self,
        id: int = Form(
            ...,
            description="id записи для перевода",
        ),
        system_prompt: Prompts = Form(
            "M. F. K. Fisher", description="системный промпт"
        ),
        user_prompt: Writers = Form(
            "Точный перевод",
            description="User prompt (задание что нужно сделать и правила)",
        ),
        params: Preset = Form(
            "cold",
            description="настройки (чем холоднее тем меньше свободы Ai (меньше фантазий)",
        ),
        origin_lang: Languages = Form("English", description="Язык оригинала"),
        destin_lang: Languages = Form("Russian", description="Язык перевода"),
        field_name: str = Form("description", description="Имя поля для обработки"),
        system_prompt2: Prompts = Form(
            "Linguist", description="системный промпт для проверки перевода"
        ),
        user_prompt2: Writers = Form(
            "Spellchecker",
            description="User prompt (задание что нужно сделать и правила) для проверки перевода",
        ),
        params2: Preset = Form(
            "cold",
            description="настройки (чем холоднее тем меньше свободы Ai (меньше фантазий)",
        ),
        analyse: bool = Form(
            False, description="анализ или перевод - используй дефолтное значение"
        ),
        session: AsyncSession = Depends(get_db),
        openai_client: AsyncOpenAI = Depends(get_openai_client),
    ):
        """
        тестовый перевод с оценкой качества
        """
        langs = LanguagePair(origin_lang=origin_lang, destin_lang=destin_lang)
        data = NewInputSchema(
            langs=langs,
            system_prompt=system_prompt.value,
            user_prompt=user_prompt.value,
            proption=params.value,
            category="wine",  # !!!
        )
        data2 = NewInputSchema(
            langs=langs,
            system_prompt=system_prompt2.value,
            user_prompt=user_prompt2.value,
            proption=params.value,
            category="wine",
        )

        # service = TranslateAnalyzeService
        result = await self.service.run_test_translate2_vllm(
            id, session, openai_client, field_name, analyse, data, data2
        )
        return result

    async def run_translate_bulk(
        self,
        system_prompt: Prompts = Form(
            "M. F. K. Fisher", description="системный промпт"
        ),
        user_prompt: Writers = Form(
            "Точный перевод",
            description="User prompt (задание что нужно сделать и правила)",
        ),
        params: Preset = Form(
            "cold",
            description="настройки (чем холоднее тем меньше свободы Ai (меньше фантазий)",
        ),
        origin_lang: Languages = Form("English", description="Язык оригинала"),
        destin_lang: Languages = Form("Russian", description="Язык перевода"),
        field_name: str = Form("description", description="Имя поля для обработки"),
        analyse: bool = Form(
            False, description="анализ или перевод - используй дефолтное значение"
        ),
        session: AsyncSession = Depends(get_db),
        openai_client: AsyncOpenAI = Depends(get_openai_client),
    ):
        """
        массовый перевод:
        """
        langs = LanguagePair(origin_lang=origin_lang, destin_lang=destin_lang)
        data = NewInputSchema(
            langs=langs,
            system_prompt=system_prompt.value,
            user_prompt=user_prompt.value,
            proption=params.value,
            category="wine",  # !!!
        )
        # service = TranslateAnalyzeService
        result = await self.service.run_pg_vllm(
            data=data.model_dump(mode="json"),
            # session=session,
            # openai_client=openai_client,
            field_name="description",
            task=2,  # 2: перевод
        )
        return True

    async def simple_translate(
        self,
        query: str = Form(..., description="запрос"),
        system_prompt_name: Prompts = Form(
            "simple_translator", description="системный промпт"
        ),
        user_prompt_name: Writers = Form(
            "search_query_translate",
            description="User prompt (задание что нужно сделать и правила)",
        ),
        proption_name: Preset = Form(
            "translatort",
            description="настройки (чем холоднее тем меньше свободы Ai (меньше фантазий)",
        ),
        lang: Languages = Form("English", description="Язык перевода"),
        session: AsyncSession = Depends(get_db),
        openai_client: AsyncOpenAI = Depends(get_openai_client),
    ):
        """
        простой перевод:
        """
        result = await self.service.simple_search(
            session,
            openai_client,
            query,
        )
        return result

        result = await self.service.simple_translate(
            session,
            openai_client,
            query,
            lang,
            proption_name,
            system_prompt_name,
            user_prompt_name,
        )
