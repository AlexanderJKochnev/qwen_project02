# app.core.services.translate_service.py
"""
service layer for translation service

1. Общая схема работы с vllm:
1.1. получение данных для сборки запроса
1.2. запрос к vllm / получение ответа
1.3. обработка ответа
1.4. сохранение результата

2. Массовая обработка
2.1. получение общих данных для сборки запроса
2.2. асинхронный цикл:
2.2.0. семафор
2.2.1. получение данных pg
2.2.2. сборка запроса

"""

import asyncio
import time
from itertools import batched
from typing import Any, Dict, List, Sequence, Set, Tuple, Type, Union

import ahocorasick
import orjson
from fastapi import HTTPException, Query
from loguru import logger  # noqa: F401
from openai import AsyncOpenAI
from sqlalchemy import func, Row, select, Select, update
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from starlette.datastructures import State

from app.core.config.database.db_async import DatabaseManager, TrackedAsyncSession
from app.core.config.project_config import settings
from app.core.exceptions import AppBaseException
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.schemas.translate_schema import (
    AnalyseBulk,
    InputSchema,
    Language,
    LanguagePair,
    LanguagePairOut,
    NewInputSchema,
    ProptionSchema,
    RequestParamsSchema,
    RequestParamsSchemaAdv,
    ResponseParamsSchema,
    SystemMessage,
    TranslateInput,
    UserMessage,
)
from app.core.types import ModelType
from app.core.utils.ahocorasick import (
    clean_text_with_aho,
    get_extractor,
    get_translations_with_aho,
    refresh_extractor,
)
from app.core.utils.background_tasks import (
    background_unique_with_async,
    background_unique_without_session__,
)
from app.core.utils.common_utils import get_nested2, group_sentences, jprint
from app.core.utils.logger_decorators import log_progress
from app.core.utils.pymorphy import lemmatize_batch
from app.core.utils.string_converters import split_to_alphanumeric
from app.core.utils.watermark import add_wtm, MARKERS_STR
from app.support.ollama.repository import (
    ISOLanguageRepository,
    PromptRepository,
    ProptionRepository,
    WriterRuleRepository,
)
from app.support.vllm.model import TranslateHelper
from app.support.vllm.repository import TranslateHelperRepository
from app.support.vllm.schemas import TranslateHelperCreate


class TranslateService:
    """
    новая версия на замену TranslationService
    """

    # переменные
    model: ModelType  # модель PG
    SEP: str = "\x00"  # безопасный разделитель - используется для обработки строк
    BATCH_SIZE: int = (
        settings.LEMMA_BATCH_SIZE
    )  # размер запроса в vllm подбирается под лимит контекста vllm
    chunk_size: int = settings.PG_CHUNK or 40  # размер чанка для postgresql
    translate_helper_repository: (
        TranslateHelperRepository  # репозиторий словаря сложных слов
    )
    # невидимые нулевой длины метки - ставятся строго в конце текста
    watermark = settings.watermark  # перевод исуственный.
    lemma_watermark = (
        settings.watermark_lemma
    )  # текст обаботан анализатором - выделены леммы и сохранены в словаре
    # сложных слов
    error_watermark = settings.watermark_third  # RESERVED
    max_concurrent = (
        settings.MAX_CONCURRENT
    )  # максимальное кол-во конкурентных запрососв в vllm

    @classmethod
    async def run_test_pg_vllm(
        cls,
        id: int,  # id записи из pg
        data: NewInputSchema,  # промпты / языки / proption / etc.
        session: Union[TrackedAsyncSession, AsyncSession],
        openai_client: AsyncOpenAI,
        field_name: str = "description",
        analyse: bool = "True",
    ) -> List[dict]:
        """
        метод для тестирования функций pg+vllm+pg
        обработка одно/нескольких записей асинхронно
        0.0 Этап сборки общих параметров (prompts, proptions, поля для данных, словари aho_corasock
        1.0 Этап загрузки данных для обработки
        2.0 Запрос к vllm ответ
        3.0 Обработка ответа
        4.0 Сохранние ответа в pg
        """
        # 0.0 Этап сборки общих параметров (prompts, proptions, поля для данных, словари aho_corasock
        request_params_list: List[RequestParamsSchemaAdv] = await cls._get_common_data_(
            field_name, data, session
        )
        request_params_list_dict = [
            r.model_dump(mode="json", include=set(ResponseParamsSchema.model_fields))
            for r in request_params_list
        ]
        # Этап загрузки данных для обработки
        # __translate_analyse_batch__, __translate_analys_load_data__
        result = []
        for request_params in request_params_list:
            query = cls.__get_query__(
                request_params,
            )

            response = await session.execute(query)
            # resp: Tuple[Row[Tuple[int, str, str]]] = response.all()  # djpdhfoftn список кортежей
            resp = response.mappings().all()  # возвращает словарь
            logger.warning(f"{resp=}, {type(resp)}")
            return resp
        return result

    @classmethod
    @background_unique_without_session__
    async def run_pg_vllm(
        cls,
        *,
        data: NewInputSchema,  # промпты / языки / proption / etc.
        session: Union[TrackedAsyncSession, AsyncSession],
        openai_client: AsyncOpenAI,
        field_name: str = "description",
        analyse: bool = True,
        app_state: State = None,
    ):
        """
        заруск массовой обработки данных в background_tasks
        обработка нескольких/множества записей асинхронно
        0.0 Этап сборки общих параметров (prompts, proptions, поля для данных, словари aho_corasock
        1.1 Асинхронный цикл / семафор
            1.0 Этап загрузки данных для обработки
            2.0 Запрос к vllm ответ
            3.0 Обработка ответа
            4.0 Сохранние ответа в pg
        """
        async with DatabaseManager.session_maker() as session:
            request_params_list: List[RequestParamsSchemaAdv] = (
                await cls._get_common_data_(field_name, data, session)
            )
        """
        request_params_list_dict = [
            r.model_dump(mode="json", include=set(ResponseParamsSchema.model_fields))
            for r in request_params_list
        ]
        jprint(request_params_list_dict)
        """
        # асинхроный цикл обработки
        for request_params in request_params_list:
            updated_count = 0
            async for weight in cls.__pg_batching__(
                # session,
                openai_client,
                request_params,
                analyse,
            ):
                updated_count += weight
            logger.critical(f"{updated_count=}")
        return True

    # 0.0 Этап сборки общих параметров (prompts, proptions, поля для данных, словари aho_corasock

    @classmethod
    async def _get_common_data_(
        cls, field_name: str, data: NewInputSchema, session: TrackedAsyncSession
    ) -> List[RequestParamsSchemaAdv]:
        """
        # 1. system/prompt, user_prompt, proption для любого количества этапов
        # 2. Aho-Corasick / загрузка или получение
        # 2.1 получение полей для оценки (оригинал-перевод)
        вызов:
        request_params_list, cleaner_auto, translator_auto, fields = (
            await cls.__analyse_translate_0__(field_name, data, session)
        )
        """
        # параметры для нескольких этапов
        request_params_list: List[RequestParamsSchemaAdv] = await cls.__get_params__(
            session, data
        )
        jprint(request_params_list)
        for tier1 in request_params_list:
            # Aho-Corasick / загрузка или получение
            tier1.cleaner_auto, tier1.translator_auto = await cls.__get_ahocorasick__(
                tier1, session
            )
            # получение полей для оценки (оригинал-перевод)
            tier1.field_origin, tier1.field_destin = (
                cls.__translate_analys_define_fields_name__(tier1, field_name)
            )
        return request_params_list

    # 1.2. запрос к vllm / получение ответа
    @classmethod
    async def _chat_vllm_(
        cls,
        request_params: Union[RequestParamsSchema, dict],
        openai_client: AsyncOpenAI,
    ) -> Tuple[str, int]:
        """
        запуск чата с vllm
        request_params: должен быть либо RequestParamsSchema или унаследован от него либо валидированный этой схемой
        словарь
        return: content: str, completion_tokens: int
        """
        if not isinstance(request_params, dict):
            request_params: dict = request_params.model_dump(
                mode="json",
                include=set(
                    RequestParamsSchema.model_fields  # исключит лишние поля из переданных данных
                ),
            )
        response = await openai_client.chat.completions.create(**request_params)
        return (
            response.choices[0].message.content.strip(),
            response.usage.completion_tokens,
        )

    # --- UTILITIES ---

    @classmethod
    async def __get_ahocorasick__(
        cls, data: Union[LanguagePairOut, Tuple[str, str]], session: AsyncSession
    ) -> Tuple[ahocorasick.Automaton, ahocorasick.Automaton]:
        """
        data: LanguagePairOut или ('en', 'ru')
        загрузка словарей aho corasick в память (await get_extractor...
        при первойм использовании - грузит из базы данных - медленно
        при последующих - берет из памяти - крайне быстро
        (словари идентифицируются по названию и зависят от пары языков и типа словаря:
         "cleaner": находит и удаляет мусорные знаки из текста
         "translator_en_ru": помошник переводчика с английского на русский)
         возвращает сслыки на словарь для очистки и словарь translate_helper
        """
        if isinstance(data, LanguagePairOut):
            lang_origin = data.origin_lang.iso
            lang_destin = data.destin_lang.iso
        else:
            lang_origin, lang_destin = data

        cleaner_auto: ahocorasick.Automaton = await get_extractor(
            "cleaner", session, {"shit": True}
        )
        task_type: str = f"translator_{lang_origin}_{lang_destin}"
        db_filter: dict = {"shit": False, "origin": lang_origin, "destin": lang_destin}
        translator_auto: ahocorasick.Automaton = await get_extractor(
            task_type, session, db_filter
        )
        return cleaner_auto, translator_auto

    @classmethod
    async def __get_params__(
        cls, session: TrackedAsyncSession, *args: NewInputSchema
    ) -> List[RequestParamsSchemaAdv]:
        """
        заполнение List[RequestParamsSchema]
        """

        async def upload_datas(
            session: TrackedAsyncSession, *args: NewInputSchema
        ) -> dict:
            """
             загрузка данных их справочников
             return:
             {
                 'system_prompt': {
                     'Lemmatizer': "... some text ...",
                     'GlossaryAnalyzer2': " ... words ..."
                 },
                 'user_prompt': {
                     'Анализ перевода2': "... text ...",
                     'Lemmatization': "... text ..."
                 },
                 'proption': {
                    'cold': {'preset': 'cold', 'num_ctx': 8192, 'temperature': 0.1, 'top_p': 0.5, 'top_k': 20, 'seed': 1, 'num_predict': 1000, 'repeat_penalty': 1.0, 'stop': None, 'min_p': 0.05, 'typical_p': 0.92, 'frequency_penalty': 0.1, 'presence_penalty': 0.0, 'thinking': False, 'active': False, 'id': 7}
                 },
                 'category': ('wine', 'wine'),
                 'langs': {
                    'English': {'name': 'English', 'suff': '_{iso}', 'iso': 'en'},
                    'Russian': {'name': 'Russian', 'suff': '_{iso}', 'iso': 'ru'}
            }
            """
            fields = NewInputSchema.model_fields.keys()
            result = dict(
                zip(fields, zip(*(tuple(getattr(d, f) for f in fields) for d in args)))
            )
            result.pop("assistance_prompt")
            repos: dict = {
                "system_prompt": PromptRepository,
                "user_prompt": WriterRuleRepository,
                # "assistance_prompt": None,
                "proption": ProptionRepository,
                "langs": ISOLanguageRepository,
            }
            for key, val in repos.items():
                if not val:
                    continue
                tmp = result.get(key)
                if isinstance(tmp[0], LanguagePair):
                    names = {v for k in tmp for v in k.model_dump().values()}
                else:
                    names = list(set(tmp))
                response: dict = await val.get_prompts(names, session)
                result[key] = response
            return result

        dd: dict = await upload_datas(session, *args)

        request_params_schema_adv: List[RequestParamsSchemaAdv] = []
        for item in args:
            system_prompt: SystemMessage = SystemMessage(
                content=get_nested2(dd, "system_prompt", item.system_prompt)
            )
            user_prompt: UserMessage = UserMessage(
                content=get_nested2(dd, "user_prompt", item.user_prompt)
            )
            messages: dict = {"messages": [system_prompt, user_prompt]}

            proption: dict = dict(get_nested2(dd, "proption", item.proption))
            logger.critical(f"{type(proption)=}, {proption=}")
            proption.pop("id", None)

            origin_lang: Language = Language(
                **get_nested2(dd, "langs", item.langs.origin_lang)
            )
            destin_lang: Language = Language(
                **get_nested2(dd, "langs", item.langs.destin_lang)
            )
            languages: dict = {"origin_lang": origin_lang, "destin_lang": destin_lang}

            category: dict = {"category": item.category}
            if not all((messages, proption, languages, category)):
                raise AppBaseException(
                    message="there is no data to fullfill RequestParamsSchemaAdv",
                    status_code=505,
                )
            request_params_schema_adv.append(
                RequestParamsSchemaAdv(**messages, **proption, **languages, **category)
            )
        return request_params_schema_adv

    @classmethod
    def __translate_analys_define_fields_name__(
        cls,
        languages: Union[LanguagePairOut, RequestParamsSchemaAdv],
        field_pref: str = "description",
    ) -> Tuple[InstrumentedAttribute, InstrumentedAttribute]:
        """
        определение полей для задачи 'анализ переводов'
        """
        try:
            model = cls.model
            fields_name: List[str] = [
                f"{field_pref}{suffix}"
                for suffix in (languages.origin_lang.suff, languages.destin_lang.suff)
            ]
            fields: Tuple[InstrumentedAttribute, InstrumentedAttribute] = tuple(
                getattr(model, field_name) for field_name in fields_name
            )
            return fields
        except Exception as e:
            logger.error(f"__translate_analys_define_fields_name__.error: {e}")
            raise AppBaseException(
                message=f"__translate_analys_define_fields_name__.error: {e}",
                status_code=505,
            )

    @classmethod
    def __get_query__(
        cls, data: RequestParamsSchemaAdv, analyse: bool = False
    ) -> Select:
        """
        создание запроса на выборку
        analyse: bool =   True запрос на анализ перевода
                          False  запрос на перевод
        """
        field_destin, field_origin = data.field_destin, data.field_origin
        #  отфильтровывает пустые поля
        query = select(cls.model.id, field_origin, field_destin).where(
            field_origin.is_not(None)
        )
        if analyse:
            query = query.where(field_destin.is_not(None))
        # если есть id - фильтр по id
        if id := data.id:
            query = query.where(cls.model.id.in_([id]))
        """
        else:  # если ids None загружает все непомеченные ватермаркой записи
            query = query.where(
                ~field_destin.endswith(cls.lemma_watermark),
                ~field_destin.endswith(cls.watermark),
            )
        """
        return query

    @classmethod
    @log_progress(every_percent=5, unit="зап", sleep_between=0.01)
    async def __pg_batching__(
        cls,
        openai_client: AsyncOpenAI,
        data: RequestParamsSchemaAdv,
        analyse: bool,
    ):
        """
        асинхронный неблокирующий конвейер -> запрос в pg -> ответ -> запрос в vllm -> ответ -> сохранение в pg
        с логированием
        """
        # инициализация семафора
        last_id, sem = None, asyncio.Semaphore(cls.max_concurrent)
        query: Select = cls.__get_query__(data, analyse)
        # -----------------
        compiled_pg = query.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
        print(f"{str(compiled_pg)=}")
        # ----------
        while True:
            async with DatabaseManager.session_maker() as session:
                rows = await cls.__fetch_chunk__(session, last_id, query)
            jprint(rows)
            if not rows:
                logger.critical("записей больше нет")
                break
            last_id = rows[-1].id
            weight = len(rows)
            yield weight

        # payload = [cls.__to_input__(r, lang_names, rps_data, aho) for r in rows]
        # results = await cls.__send_batch__(openai_client, payload, sem)
        # async with DatabaseManager.session_maker() as session:
        #      weight = await cls.__save__(session, rows, results)
        # yield weight

    @classmethod
    async def __fetch_chunk__(cls, session, last_id: int, q: Select) -> List[Dict]:
        """
        запрос данных из PG чанками
        q - select со всеми фильтрами
        """
        if last_id is not None:
            q: Select = (
                q.where(cls.model.id > last_id)
                .order_by(cls.model.id)
                .limit(cls.chunk_size)
            )
        # return (await session.execute(q)).all()  # список кортежей
        return (await session.execute(q)).mappings().all()  # список словарей


class TranslateServiceTests(TranslateService):
    """
    тесты для TranslateService
    """

    @classmethod
    async def _chat_vllm_(
        cls,
        request_params: Union[RequestParamsSchema, dict],
        openai_client: AsyncOpenAI,
    ) -> Tuple[str, int]:
        """
        выводит дополнительную информацию
        """
        start_ms = time.time() * 1000
        gpu_start = time.time() * 1000
        content, completion_tokens = await super()._chat_vllm_(
            request_params, openai_client
        )

        gpu_end_ms = time.time() * 1000
        gpu_duration_sec = (gpu_end_ms - gpu_start) / 1000
        total_duration_sec = (gpu_end_ms - start_ms) / 1000
