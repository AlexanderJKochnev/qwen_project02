# app.support.vllm.router.py
from dataclasses import asdict
from typing import List, Optional

# app.suport.ollama.router.py
from fastapi import BackgroundTasks, Depends, Form, HTTPException, Query
from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import DatabaseManager, get_db
from app.core.enum import Drinkfield, Handbooks, Languages, Preset, Prompts, Writers
from app.core.routers.base import BaseRouter, LightRouter
from app.core.schemas.translate_schema import LanguagePair
from app.core.services.translate_service import TranslationService
from app.core.utils.common_utils import jprint
from app.dependencies import get_openai_client, get_translation_service
from app.support.ollama.repository import ISOLanguageRepository
from app.support.vllm.dataclasses import (
    DrinkTranslateData,
    HandbookTranslateData,
    TranslateHelpData,
)
from app.support.vllm.model import TranslateHelper, TranslateRawData
from app.support.vllm.repository import TranslateRawDataRepository  # NOQA: F401
from app.support.vllm.schemas import (
    TranslateHelperCreate,
    TranslateRawDataCreate,
    TranslateRawDataUpdate,
)

# from app.core.utils.common_utils import compare_lists_compact, jprint
# from app.support.ollama.model import Prompt, ISOLanguage, Proption, WriterRule
from app.support.vllm.service import TranslateHelperService, VLLMService


class VllmRouter(LightRouter):
    """языковые модели для OLLAMA"""

    def __init__(self):
        super().__init__(prefix="/vllm")
        self.service = VLLMService()

    def setup_routes(self):
        self.router.add_api_route(
            "/translate2",
            self.get_translate_prompts,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/translate3",
            self.get_translate_precise2,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/bulk_test",
            self.bulk_test,
            methods=["GET"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/adv_test",
            self.adv_test,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/handbooks_translate",
            self.handbook_translate,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/drink_translate",
            self.drink_translate,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        self.router.add_api_route(
            "/test",
            self.test,
            methods=["GET"],
            openapi_extra={"x-request-schema": None},
        )
        # super().setup_routes()

    async def get_translate_prompts(
        self,
        phrase: str = Form(..., description="Текст для перевода."),
        prompt: Prompts = Form(
            ..., description="системный prompt. Должен содержать ключевое слово {lang}"
        ),
        proption: Preset = Form(..., description="Типовые настройки качество/скорость"),
        writer: Writers = Form(
            ...,
            description="Типовые правила перевода. "
            "Должны содержать ключевые слова {lang} и {phrase}",
        ),
        langs: Languages = Form(..., description="Язык перевода"),
        subcategory: str = Form("wine", description="категория напитка"),
        session: AsyncSession = Depends(get_db),
        translation_service: TranslationService = Depends(get_translation_service),
    ):
        """
        тестирование промптов для перевода:
        """
        try:
            result = await self.service.get_translate2(
                phrase,
                prompt,
                proption,
                writer,
                langs,
                subcategory,
                session,
                translation_service,
            )
            return result
        except Exception as e:
            raise HTTPException(status_code=501, detail=e)

    async def get_translate_precise2(
        self,
        phrase: str = Form(..., description="Текст для перевода на английском языке."),
        prompt: str = Form(
            ...,
            description="Системный промпт. Должен содержать ключевое слово {lang} для подстановки языка.",
        ),
        writer: Optional[str] = Form(
            None,
            description="Типовые правила перевода (предустановленные шаблоны промптов).",
        ),
        lang: Languages = Form(..., description="Язык перевода. Выбрать из списка"),
        subcategory: str = Form(
            "wine", description="категория напитка (красное вино, " "абсент, ром ...)"
        ),
        temperature: float = Form(
            0.1, ge=0.0, le=2.0, description="Температура генерации..."
        ),
        top_p: float = Form(0.85, ge=0.0, le=1.0, description="Nucleus sampling..."),
        top_k: int = Form(
            50,
            ge=0,
            le=200,
            description="Ограничение выборки K наиболее вероятных токенов...",
        ),
        frequency_penalty: float = Form(
            0.2, ge=-2.0, le=2.0, description="Штраф за повторение токенов..."
        ),
        presence_penalty: float = Form(
            0.1, ge=-2.0, le=2.0, description="Штраф за повторение тем..."
        ),
        repeat_penalty: float = Form(
            1.1, ge=0.5, le=2.0, description="Экспоненциальный штраф за повторение..."
        ),
        max_tokens: int = Form(
            2048, ge=1, le=4096, description="Максимальное количество токенов..."
        ),
        seed: Optional[int] = Form(
            None, ge=0, le=2147483647, description="Сид для воспроизводимости..."
        ),
        min_p: float = Form(
            0.04, ge=0.0, le=1.0, description="Минимальная вероятность токена..."
        ),
        typical_p: float = Form(
            0.92, ge=0.0, le=1.0, description="Typical sampling..."
        ),
        translation_service: TranslationService = Depends(get_translation_service),
    ):
        """
        тестирование перевода - тонкие настройки
        Form применяется потому что query не вывозит размер данных
        """

        result = await translation_service.translate(
            phrase=phrase,
            system_prompt=prompt,
            user_prompt=writer,
            lang=lang,
            drink=subcategory,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k,
            max_tokens=max_tokens,
            seed=seed,
            frequency_penalty=frequency_penalty,
            presence_penalty=presence_penalty,
            repeat_penalty=repeat_penalty,
            min_p=min_p,
            typical_p=typical_p,
            stop=["<|im_end|>", "<|endoftext|>", "\n\n"],
        )
        return result

    async def bulk_test(
        self,
        background_tasks: BackgroundTasks,
        translation_service: TranslationService = Depends(get_translation_service),
        subcat: str = Query(
            ...,
            description="значение субкатегории - либо id либо имя на анг (нужно "
            "угадать)",
        ),
        chunk: int = Query(20, description="размер выборки для тестирования"),
        lang: Languages = Query(..., description="Язык перевода"),
    ):
        """
        тестирование массового перевода background_tasks
        """
        await self.service.bulk_test(
            session_factory=DatabaseManager.session_maker,
            translation_service=translation_service,
            subcat=subcat,
            chunk=chunk,
            lang=lang.value,
            background_tasks=background_tasks,
        )
        return {"result": "Translation started in backgound taska"}

    async def adv_test(
        self,
        background_tasks: BackgroundTasks,
        # session: AsyncSession = Depends(get_db),
        translation_service: TranslationService = Depends(get_translation_service),
        author: List[Prompts] = Form(
            ..., description="для выбора нескольких значений используй Alt"
        ),
        user_prompt: List[Writers] = Form(
            ..., description="для выбора нескольких значений используй Alt"
        ),
        params: List[Preset] = Form(
            ..., description="для выбора нескольких значений используй Alt"
        ),
        subcat: str = Form(..., description="id субкатегориии"),
        chunk: int = Form(1, description="размер выборки для тестирования"),
        lang: Languages = Form(..., description="Язык перевода"),
    ):
        """
        тестирование перевода:
        в зависимости от цели:
        - сравнить двух (или более) авторов: выбрать двух или более авторов, остальное в по одному
        - сравнить user_prompt: выбрать два или более user_prompt, остальное по одному
        и так далее
        """
        author = [item.value for item in author]
        user_prompt = [item.value for item in user_prompt]
        params = [item.value for item in params]
        await self.service.adv_test(
            session_factory=DatabaseManager.session_maker,
            translation_service=translation_service,
            author=author,
            user_prompt=user_prompt,
            param=params,
            subcat=subcat,
            chunk=chunk,
            lang=lang.value,
            background_tasks=background_tasks,
        )
        return {"result": "Translation started in backgound taska"}

    async def handbook_translate(
        self,
        background_tasks: BackgroundTasks,
        session: AsyncSession = Depends(get_db),
        translation_service: TranslationService = Depends(get_translation_service),
        handbook: Handbooks = Query(..., description="справочник"),
        language_origin: Languages = Query(..., description="язык оригинала"),
        language_destination: Languages = Query(..., description="язык перевода"),
        author: Prompts = Query(..., description="переводчик"),
        user_prompt: Writers = Query(..., description="промпт"),
        params: Preset = Query(..., description="настройки"),
        chunk: int = Query(25, description="чанк"),
        score_threshold: int = Query(
            10, ge=1, le=10, description="нижний порог приемлемой оценки"
        ),
        expert_user_prompt: Writers = Query(
            "Expert_not_for_translate", description="промпт эксперта"
        ),
        expert_system_prompt: Prompts = Query(
            "Expert_not_for_translate", description="переводчик"
        ),
    ):
        """
        перевод справочников
        """
        data = await HandbookTranslateData.load_from_db(
            system=author,
            language_origin1=language_origin.value,
            language_destination1=language_destination.value,
            user=user_prompt,
            proption=params,
            chunk1=chunk,
            field="name",
            handbook1=handbook.value,
            score=score_threshold,
            expert_user=expert_user_prompt,
            expert_system=expert_system_prompt,
            session=session,
        )
        response = await self.service.handbook_translate(
            session_factory=DatabaseManager.session_maker,
            translation_service=translation_service,
            dataclass=data,
            background_tasks=background_tasks,
        )
        return response

    async def test(
        self,
        background_tasks: BackgroundTasks,
        search: str = Query(...),
        session: AsyncSession = Depends(get_db),
    ):
        """
        тест различных методов
        """
        # model: tuple(field_name)
        data = await TranslateHelpData.load_from_db(
            word1="auver",
            language_origin1="English",
            language_destination1="Russian",
            approved1=True,
            session=session,
        )
        res = asdict(data)
        response = await TranslateHelperService.update_translate(
            session_factory=DatabaseManager.session_maker,
            d=data,
            background_tasks=background_tasks,
        )
        jprint(response)  # test purpose
        return res

    async def drink_translate(
        self,
        background_tasks: BackgroundTasks,
        session: AsyncSession = Depends(get_db),
        translation_service: TranslationService = Depends(get_translation_service),
        user_prompt: Writers = Query(..., description="промпт"),
        author: Prompts = Query(..., description="переводчик"),
        params: Preset = Query(..., description="настройки"),
        language_origin: Languages = Query(..., description="язык оригинала"),
        language_destination: Languages = Query(..., description="язык оригинала"),
        chunk: int = Query(25, description="чанк"),
        fieldname: Drinkfield = Query(
            "description", description="имя переводимого поля"
        ),
        score_threshold: int = Query(
            8, ge=1, le=10, description="нижний порог приемлемой " "оценки"
        ),
        expert_user_prompt: Writers = Query(
            "Expert_not_for_translate", description="промпт эксперта"
        ),
        expert_system_prompt: Prompts = Query(
            "Expert_not_for_translate", description="переводчик"
        ),
    ):
        """
        сервис массового перевода описаний
        user_prompt привязан к подкатегориям
        """
        data = await DrinkTranslateData.load_from_db(
            system=author,
            language_origin1=language_origin.value,
            language_destination1=language_destination.value,
            user=user_prompt,
            proption=params,
            chunk1=chunk,
            field=fieldname.value,
            score=score_threshold,
            expert_system=expert_system_prompt,
            expert_user=expert_user_prompt,
            session=session,
        )
        await self.service.handbook_translate(
            session_factory=DatabaseManager.session_maker,
            translation_service=translation_service,
            dataclass=data,
            background_tasks=background_tasks,
        )
        return {"result": "backgound process running"}


class TranslateRawDataRouter(BaseRouter):
    def __init__(self):
        super().__init__(
            model=TranslateRawData,
            prefix="/translaterawdata",
        )

    async def create(
        self, request: Request, data: TranslateRawDataCreate, session: AsyncSession = Depends(get_db)
    ):
        return await super().create(request, data, session)

    async def patch(
        self,
        request: Request,
        id: int,
        data: TranslateRawDataUpdate,
        background_tasks: BackgroundTasks,
        session: AsyncSession = Depends(get_db),
    ):
        return await super().patch(request, id, data, background_tasks, session)

    async def create_relation(
        self, request: Request, data: TranslateRawDataCreate, session: AsyncSession = Depends(get_db)
    ):
        result = await super().create_relation(request, data, session)
        return result


class TranslateHelperRouter(BaseRouter):
    def __init__(self):
        super().__init__(
            model=TranslateHelper,
            prefix="/translatehelper",
        )
        self.arrayName: str = "drow"
        self.service = TranslateHelperService

    def setup_routes(self):
        self.setup_route_custom("/get_dict", self.get_dict, "GET")
        self.setup_route_adv(
            "create", "get", "search_all", "get_one", "patch", "delete"
        )
        self.setup_route_custom("/add", self.add_drow, "POST")
        self.setup_route_custom("/remove", self.remove_drow, "POST")

    async def create(
        self, request: Request,
        word: str = Form(..., description="слово или фраза"),
        translate: List[str] = Form(..., description="предпочитаемый перевод"),
        source: Languages = Form(..., description="языка оригинала"),
        destination: Languages = Form(..., description="языка перевода"),
        replace: bool = Form(
            False,
            description="True - мусор для замены перед переводом, "
            "False - подсказка переводчику",
        ),
        approved: bool = Form(
            False,
            description="True - перевод проверен и одобрен, "
            "False - перевод не одобрен",
        ),
        session: AsyncSession = Depends(get_db),
    ):
        tmp = set(translate[0].split(","))
        langs: dict = await ISOLanguageRepository.get_lang2_by_name(session)
        origin = langs.get(source.value)
        destin = langs.get(destination.value)
        data = TranslateHelperCreate(
            word=word, drow=tmp, shit=replace, origin=origin, destin=destin
        )
        return await self.service.create(request, session, data)

    async def add_drow(
        self,  request: Request,
        background_tasks: BackgroundTasks,
        word: str = Form(..., description="слово или фраза"),
        source: Languages = Form(..., description="языка оригинала"),
        destination: Languages = Form(..., description="языка перевода"),
        translate: List[str] = Form(..., description="предпочитаемый перевод"),
        replace: bool = Form(
            False,
            description="True - мусор для замены перед переводом, "
            "False - подсказка переводчику",
        ),
        approved: bool = Form(
            True,
            description="True - перевод проверен и одобрен, "
            "False - перевод не одобрен",
        ),
        session: AsyncSession = Depends(get_db),
    ):
        """
        проверка - есть отсутствует запись, то создает
        если есть то дополняет translate вариантами
        data: Update pydantic model
        """
        tmp = set(translate[0].split(","))
        langs: dict = await ISOLanguageRepository.get_lang2_by_name(session)
        origin = langs.get(source.value)
        destin = langs.get(destination.value)
        data = self.update_schema(
            word=word,
            drow=tmp,
            replace=replace,
            origin=origin,
            destin=destin,
            approved=approved,
        )
        result: dict = await self.service.set_add_single(request, session, data)
        return result

    async def remove_drow(
        self,
        background_tasks: BackgroundTasks,
        word: str = Form(..., description="слово или фраза"),
        source: Languages = Form(..., description="языка оригинала"),
        destination: Languages = Form(..., description="языка перевода"),
        translate: List[str] = Form(
            ..., description="удалить из перечня предпочитаемых переводов"
        ),
        replace: bool = Form(
            False,
            description="True - мусор для замены перед переводом, "
            "False - подсказка переводчику",
        ),
        session: AsyncSession = Depends(get_db),
    ):
        """
        проверка - есть отсутствует запись, то создает
        если есть то дополняет translate варинатами
        data: Update pydantic model
        """
        tmp = set(translate[0].split(","))
        langs: dict = await ISOLanguageRepository.get_lang2_by_name(session)
        origin = langs.get(source.value)
        destin = langs.get(destination.value)
        data = self.update_schema(
            word=word, drow=tmp, replace=replace, origin=origin, destin=destin
        )
        result: dict = await self.service.set_remove_single(session, data)
        # approved = result.get('approved')
        """
        if approved:
            data1 = TranslateHelpData.load_from_db(
                word1=word, language_origin1=source, language_destination1=destination, approved1=approved,
                session=session
            )
        # await TranslateHelperService.update_translate
        """
        return result

    async def get_dict(
        self, session: AsyncSession = Depends(get_db), replace: bool = True
    ):  # = Query(..., description="да/нет")):
        filter = {"shit": replace}
        return await self.service.get_dict(session, filter)

    async def run_lemmatization(
        self,
        origin_lang: Languages = Form(..., description="Язык оригинала"),
        destin_lang: Languages = Form(..., description="Язык перевода"),
        session: AsyncSession = Depends(get_db),
        openai_client: AsyncOpenAI = Depends(get_openai_client),
    ) -> dict:
        """
        пробегает по таблице и приводить переводы на русском языке в начальную форму
        """
        language = LanguagePair(origin_lang=origin_lang, destin_lang=destin_lang)
        result = await self.service.run_translate_analysis(
            session=session, openai_client=openai_client, language=language
        )
        return {"result": True}