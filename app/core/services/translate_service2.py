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
import json
from string import Template
from typing import Any, Dict, List, Set, Tuple, Union
import re
import ahocorasick
from loguru import logger  # noqa: F401
from openai import AsyncOpenAI
from sqlalchemy import Column, func, or_, Result, select, Select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from starlette.datastructures import State

from app.core.config.database.db_async import db_manager, TrackedAsyncSession
from app.core.config.database.openai_async import openai_provider
from app.core.config.project_config import settings
from app.core.exceptions import AppBaseException

# from app.core.repositories.chunk_repository import ChunkRepository
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.repositories.vllm_repository import VllmRepository
from app.core.repositories.watermark_repository import WatermarkRepository
from app.core.schemas.translate_schema import (
    Language,
    LanguagePair,
    LanguagePairOut,
    NewInputSchema,
    ProptionSchema,
    RequestParamsSchema,
    RequestParamsSchemaAdv,
    ResponseParamsSchema,
    SpellCheckerInputSchema,
    SystemMessage,
    UserMessage,
)
from app.core.types import ModelType
from app.core.utils.ahocorasick import (
    clean_text_with_aho,
    get_extractor,
    get_translations_with_aho,
)
from app.core.utils.alchemy_utils import get_count
from app.core.utils.background_tasks import (
    background_unique_without_session__,
    redis_background_task,
)
from app.core.utils.common_utils import get_nested2, group_sentences, jprint
from app.core.utils.converters import (
    convert_tuple_dict_set,
    hints_parse,
    hints_prepaire,
)
from app.core.utils.decorators import analyse_vllm_performance, measure_vllm_performance
from app.core.utils.logger_decorators import log_progress
from app.core.utils.pymorphy import lemmatize_batch
from app.core.utils.string_converters import split_to_alphanumeric
from app.core.utils.watermark import add_wtm
from app.dependencies import get_openai_client
from app.support.ollama.repository import (
    ISOLanguageRepository,
    PromptRepository,
    ProptionRepository,
    WriterRuleRepository,
)
from app.support.vllm.repository import TranslateHelperRepository


class TranslateService:
    """
    новая версия на замену TranslationService
    """

    # переменные
    model: ModelType  # модель PG
    repository: Union[Repository, WatermarkRepository, VllmRepository]
    vllm_repository = VllmRepository
    SEP: str = "\x00"  # безопасный разделитель - используется для обработки строк
    BATCH_SIZE: int = (
        settings.LEMMA_BATCH_SIZE
    )  # размер запроса в vllm подбирается под лимит контекста vllm
    translate_helper_repository = (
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
    )  # максимальное кол-во конкурентных запрососв в vllm должно быть согласовано с
    # --max-num-seqs в настройках vllm сейчас 6
    # chunk_size: int = settings.PG_CHUNK or 40  # размер чанка для postgresql
    chunk_size_corellated: int = (
        max_concurrent * 10
    )  # коррелируем с max_concurren что бы не раздувать память
    max_group_sentence_size = settings.MAX_GROUP_SENTENCE_SIZE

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
            field_name, session, data
        )
        request_params_list_dict = [
            r.model_dump(mode="json", include=set(ResponseParamsSchema.model_fields))
            for r in request_params_list
        ]

        result = []
        for n, request_params in enumerate(request_params_list):
            # Загрузка данных из pg для обработки
            query = cls.get_query(request_params, id)
            response: Result = await session.execute(query)
            # prepare for vllm request далее кастомный метод для обработки и подготовки словаря для загрузки в vllm
            resp, *_ = cls.prepare_vllm_analyse(response, request_params)
            result2 = []
            for data in resp:
                # request_params + loaded data = prompt for  vllm
                inst_dict: dict = cls.make_chat_message_analyse(request_params, data)
                # apply vllm
                chat_complete: dict = await cls.test_convert_chat_response(
                    inst_dict, openai_client
                )
                useful_result = cls.useful_test_converter(chat_complete)
                result2.append(useful_result)
        tests = await cls.repository.search_watermark(
            session, "lemma", "description_ru"
        )
        logger.warning("---------------------------")
        jprint(tests)
        tests = await cls.repository.search_no_mark(session, "lemma", "description_ru")
        logger.warning("---------------------------")
        jprint(tests)
        return result2

    @classmethod
    async def run_test_translate_vllm(
        cls,
        id: int,  # id записи из pg
        data: NewInputSchema,  # промпты / языки / proption / etc.
        session: Union[TrackedAsyncSession, AsyncSession],
        openai_client: AsyncOpenAI,
        field_name: str = "description",
        analyse: bool = "True",
    ) -> List[dict]:
        """
        метод для тестирования функций перевода pg+vllm+pg
        обработка одно/нескольких записей асинхронно
        0.0 Этап сборки общих параметров (prompts, proptions, поля для данных, словари aho_corasock
        1.0 Этап загрузки данных для обработки
        2.0 Запрос к vllm ответ
        3.0 Обработка ответа
        4.0 Сохранние ответа в pg
        """
        # 0.0 Этап сборки общих параметров (prompts, proptions, поля для данных, словари aho_corasock
        request_params_list: List[RequestParamsSchemaAdv] = await cls._get_common_data_(
            field_name, session, data
        )
        func_list: tuple = (cls.tier_1_translate,)
        result = []
        for n, request_params in enumerate(request_params_list):
            # Загрузка данных из pg для обработки
            result2 = await func_list[n](session, openai_client, request_params, id)
        return result2

    @classmethod
    async def run_test_translate2_vllm(
        cls,
        id: int,  # id записи из pg
        session: Union[TrackedAsyncSession, AsyncSession],
        openai_client: AsyncOpenAI,
        field_name: str = "description",
        analyse: bool = "True",
        *args: NewInputSchema,
    ) -> List[dict]:
        """
        метод для тестирования функций перевода pg+vllm+pg
        ДВА ШАГА - 1. ПЕРЕВОД 2. ОЦЕНКА КАЧЕСТВА ПЕРЕВОДА
        Пока проходит тестирование
        обработка одно/нескольких записей асинхронно
        0.0 Этап сборки общих параметров (prompts, proptions, поля для данных, словари aho_corasock
        1.0 Этап загрузки данных для обработки
        2.0 Запрос к vllm ответ
        3.0 Обработка ответа
        4.0 Сохранние ответа в pg
        """
        # 0.0 Этап сборки общих параметров (prompts, proptions, поля для данных, словари aho_corasock
        request_params_list: List[RequestParamsSchemaAdv] = await cls._get_common_data_(
            field_name, session, *args
        )
        """
        request_params_list_dict = [
            r.model_dump(mode="json", include=set(ResponseParamsSchema.model_fields))
            for r in request_params_list
        ]
        """
        func_list: tuple = (cls.tier_1_translate, cls.tier_2_spellcheking)
        result2: List[Dict] = []
        for n, request_params in enumerate(request_params_list):
            if result2:
                request_params.translate = result2[-1].get(
                    "content"
                )  # анализируемый перевод
                request_params.original = result2[-1].get("original")
                if hints := result2[-1].get("hints"):
                    request_params.content = hints_prepaire(hints)  # подсказки
                    # request_params.content_dict = hints  # подсказки в словарной форме
            result2: List[Dict] = await func_list[n](
                session, openai_client, request_params, id
            )
        return result2

    @classmethod
    @redis_background_task
    async def run_pg_vllm(
        cls,
        #  *,
        data: dict,  # NewInputSchema,  # промпты / языки / proption / etc.
        # session: Union[TrackedAsyncSession, AsyncSession],
        # openai_client: AsyncOpenAI,
        field_name: str = "description",
        task: int = 1,  # 1: анализ перевода, 2: перевод
        # app_state: State = None,
    ):
        """
        # @background_unique_without_session__
        заруск массовой обработки данных в background_tasks
        обработка нескольких/множества записей асинхронно
        0.0 Этап сборки общих параметров (prompts, proptions, поля для данных, словари aho_corasock
        1.1 Асинхронный цикл / семафор
            1.0 Этап загрузки данных для обработки
            2.0 Запрос к vllm ответ
            3.0 Обработка ответа
            4.0 Сохранние ответа в pg
        """
        data = NewInputSchema(**data)
        openai_client: AsyncOpenAI = await openai_provider.get_client()
        # методы обработки запросов vllm {id: (pre, after)}
        methods: Dict[int, Tuple[Any, Any, Any]] = {
            1: (
                cls.tier2_analyze,
                cls.__update_translate_helper__,
                cls.get_query,
            ),  # analyses
            2: (
                cls.tier2_translate,
                cls.__update_translate__,
                cls.get_translate_query,
            ),  # translate
        }
        tier2, tier3, get_query = methods.get(task)

        # 0.0 Этап сборки общих параметров (prompts, proptions, поля для данных, словари aho_corasock
        async with db_manager.session_maker() as session:
            request_params_list: List[RequestParamsSchemaAdv] = (
                await cls._get_common_data_(field_name, session, data)
            )
        # 1.1. асинхроный цикл обработки
        for request_params in request_params_list:
            updated_count = 0
            last_id, sem = None, asyncio.Semaphore(cls.max_concurrent)
            query: Select = get_query(request_params)
            # query = query.where(cls.model.id < 3500)  # удалить после тестирования
            n = 0
            total = await get_count(query, session)
            async for last_id in cls.__pg_batching__(
                # session,
                openai_client,
                request_params,
                tier2,
                tier3,  # это методы pre и after
                sem,
                query,
                last_id,
                total=total,  # это аргумент для декоратора
            ):
                await asyncio.sleep(0)

        return True

    # --- перегружаемые методы
    @classmethod
    def get_query(cls, data: RequestParamsSchemaAdv, id: int = None) -> Select:
        """
        OVERRIDE
        создание запроса на выборку ДОЛЖЕН СОДЕРЖАТЬ ID НА ПЕРВОМ МЕСТЕ,
        а также поля сожержащие данные для обработки
        этот метод - для анализа
        для других нужд - переписать
        """
        field_destin, field_origin = data.field_destin, data.field_origin
        #  отфильтровывает пустые поля
        query = select(cls.model.id, field_origin, field_destin).where(
            field_origin.is_not(None), field_destin.is_not(None)
        )
        # если есть id - фильтр по id
        if id:
            query = query.where(cls.model.id.in_([id]))
        else:  # если ids None загружает все непомеченные ватермаркой записи
            query = query.where(
                ~field_destin.endswith(cls.lemma_watermark),  # запись еще не обработана
                ~field_origin.endswith(cls.watermark),  # перевод не ai generated
            )
        return query

    @classmethod
    def get_translate_query(
        cls, data: RequestParamsSchemaAdv, id: int | List[int] = None
    ) -> Select:
        """
        создание запроса на выборку ДОЛЖЕН СОДЕРЖАТЬ ID НА ПЕРВОМ МЕСТЕ,
        а также поля сожержащие данные для обработки
        этот метод - для перевода
        """
        field_destin, field_origin = data.field_destin, data.field_origin
        query: Select = select(cls.model.id, field_origin, field_destin)
        # фильтры
        # не пустые origin
        query: Select = query.where(func.btrim(field_origin) != "")
        # если передан id
        if id:
            if isinstance(id, int):
                id: List[id] = [id]
            query: Select = query.where(cls.model.id.in_(id))
        else:  # если id не передан
            query: Select = query.where(
                or_(func.btrim(field_destin) == "", field_destin.is_(None))
            )
        # сортировка см chunk_repository
        # limit см chunk_repository
        # query = query.where(cls.model.id < 1000)  # удалить после тестирования
        return query

    @classmethod
    def prepare_vllm_analyse(
        cls, data: Result, request_params: RequestParamsSchemaAdv
    ) -> Union[Tuple[List[Tuple[str, str, str]], int, List[int]], None]:
        """
        получает Result
        преобразовать в список кортежей data.all()
        преобразовать в список словарей data.mapping.all()
        на выходе список готовых словарей для диалога с vllm
        именно этот метод для анализа переводов - если нужно иное - перегрузить
        - очистка от нудевых записей ?
        - очистка от мусора
        - разбиение на предложения (что бы прошло vllm)
        - получаем подсказки
        возвращает
        return List[(origin, translate, hints)], last_id
        """
        result: List[Tuple[str, str, str]] = []  # origin, translate, hints
        ids: list = []  # список id
        # преобразовать в список кортежей data.all()
        data_list: list = data.all()
        if not data_list:
            return [], None, ids
        last_id = data_list[-1][0]
        cleaner_auto = request_params.cleaner_auto
        translator_auto = request_params.translator_auto
        for id, original, translate in data_list:
            ids.append(id)
            # защита от NULL / пустых
            original = (original or "").strip()
            translate = (translate or "").strip()
            if not original or not translate:
                logger.debug(f"translate_analyse_batch: строка {id} пропущена (пустая)")
                continue
            # очистка от мусора
            original = clean_text_with_aho(original, cleaner_auto)
            translate = clean_text_with_aho(translate, cleaner_auto)
            # разбиение на предложения (что бы прошло vllm)
            # точки не совпали — берём весь текст целиком, не рискуем разбиением
            if original.count(".") != translate.count("."):
                hints = cls.__get_hints_translator__(original, translator_auto)
                result.append((original, translate, hints))
                continue
            # точки совпали — режем на группы и сопоставляем по индексу
            original_list = group_sentences(original, cls.max_group_sentence_size)
            translate_list = group_sentences(translate, cls.max_group_sentence_size)
            # СТРАХОВКА: если group_sentence разошёлся — тоже откатываемся
            #      на весь текст целиком. min() НЕ используем — он бы молча
            #      выбросил хвосты с одной стороны.
            if len(original_list) != len(translate_list):
                """
                logger.warning(
                    f"translate_analyse_batch: строка {id} — точки совпали ({original.count(".")}/{translate.count(".")}), "
                    f"но группы разошлись (origin={len(original_list)}, translate={len(translate_list)}). "
                    f"Беру текст целиком. {original} / {translate}"
                )
                """
                hints = cls.__get_hints_translator__(original, translator_auto)
                result.append((original, translate, hints))
                continue

            for n, origin in enumerate(original_list):
                hints = cls.__get_hints_translator__(
                    origin, translator_auto
                )  # получение подсказок
                result.append((origin, translate_list[n], hints))
        return result, last_id, ids

    @classmethod
    def prepare_vllm_translate(
        cls, data: Result, request_params: RequestParamsSchemaAdv
    ) -> Union[Tuple[List[Tuple[str, str, str]], int, List[int]], None]:
        """
        получает Result (одна или несколько записей в формате Select)
        преобразовать в список кортежей data.all()
        List[origin, translate, hints]
        преобразовать в список словарей data.mapping.all()
        List[{origin: val, translate: val, hints: Dict]
        на выходе список готовых словарей для диалога с vllm
        именно этот метод для анализа переводов - если нужно иное - перегрузить
        - очистка от нулевых записей ?
        - очистка от мусора
        - разбиение на предложения (что бы прошло vllm)
        - получаем подсказки
        возвращает
        return List[(origin, translate, hints)], last_id
        """
        result: List[Tuple[str, str, str]] = []  # origin, translate, hints
        ids: list = []  # список id
        # преобразовать в список кортежей data.all()
        data_list: List = data.all()
        if not data_list:
            return [], None, ids
        last_id = data_list[-1][0]
        cleaner_auto = request_params.cleaner_auto
        translator_auto = request_params.translator_auto
        for id, original, translate in data_list:
            ids.append(id)
            # защита от NULL / пустых
            original = (original or "").strip()
            translate = (translate or "").strip()
            if not original:  # хотя на это есть фильтр в select
                logger.debug(f"translate_batch: строка {id} пропущена (пустая)")
                continue
            hints = cls.__get_hints_translator__(original, translator_auto)
            result.append((original, translate, hints))
        return result, last_id, ids
        # return None, None, None

    @classmethod
    def make_chat_message_analyse(
        cls, request_param: RequestParamsSchemaAdv, data: Tuple[str, str, str]
    ) -> dict:
        """
        OVERRIDE
        собирает запрос в vllm
        data: origin,, translate, hints
        """
        # request_instance: RequestParamsSchemaAdv = request_param.model_copy(deep=True)
        # request_instance.original = data[0]
        # request_instance.translate = data[1]
        user_prompt: str = request_param.messages[1].content
        placeholders: dict = {
            "phrase": data[0],
            "translate": data[1],
            "lang_origin": request_param.origin_lang.name,
            "lang_dest": request_param.destin_lang.name,
            "translation_hints": data[2],
        }
        # content = Template(user_prompt).safe_substitute(placeholders)
        # в этом случае нужно заменить {placeholder} на $placeholder
        # тогда не нужно будет экранировть {} (применять двойные {{}}
        # но нужно экранировать $$
        content = user_prompt.format(**placeholders)
        request_param_dict = request_param.model_dump(
            mode="json", include=set(RequestParamsSchema.model_fields)
        )
        request_param_dict["messages"][1]["content"] = user_prompt.format(
            **placeholders
        )
        return request_param_dict

    @classmethod
    @measure_vllm_performance(tokens_field="completion_tokens")
    async def test_convert_chat_response(
        cls, inst_dict: dict, openai_client: AsyncOpenAI
    ) -> dict:
        """
        OVERRIGHT
        конвертирует ответ чата в полезную информацию
        [
          {
            "id": "chatcmpl-88ca5386db584e489caa156d51742aa4",
            "choices": [
              {
                "finish_reason": "stop",
                "index": 0,
                "logprobs": null,
                "message": {
                  "content": "Intense-> Насыщенное\nconcentrated-> полнотелое\ndeep ruby-colored-> глубокого рубинового оттенка\nelegant-> элегантные\ncomplex aromas-> сложные ароматы\nred fruits-> красных фруктов\nsweet-> сладкими\nbalanced-> сбалансированными\ntannins-> танинами\nlong finish-> послевкусием",
                  "refusal": null,
                  "role": "assistant",
                  "annotations": null,
                  "audio": null,
                  "function_call": null,
                  "tool_calls": [],
                  "reasoning_content": null
                },
                "stop_reason": 106
              }
            ],
            "created": 1791959123,
            "model": "/model",
            "object": "chat.completion",
            "service_tier": null,
            "system_fingerprint": null,
            "usage": {
              "completion_tokens": 80,
              "prompt_tokens": 1030,
              "total_tokens": 1110,
              "completion_tokens_details": null,
              "prompt_tokens_details": null
            },
            "prompt_logprobs": null,
            "execution_time_second": 3.045,
            "tokens_per_second": 26.27
          }
        ]
        """

        # choices.0.finish_reason
        # choices.0.message.content
        # "execution_time_second"
        # "tokens_per_second"
        # "usage"."completion_tokens"
        # "usage"."prompt_tokens"
        # "usage"."total_tokens"
        # "usage"."completion_tokens_details"
        # "usage"."prompt_tokens_details"

        return await cls.vllm_repository.__chat_vllm__(inst_dict, openai_client)

    @classmethod
    @analyse_vllm_performance(tokens_field="completion_tokens")
    async def analyse_chat_response(
        cls, inst_dict: dict, openai_client: AsyncOpenAI
    ) -> Union[dict, str]:
        """
        конвертирует ответ чата в пригодную для массовой обработки (см декоратор)
        """
        return await cls.vllm_repository.__chat_vllm__(inst_dict, openai_client)

    @classmethod
    def analyse_string_to_dict(
        cls, text_list: List[str], original_list: List[str] = None, check: bool = False
    ) -> Dict[str, Set[str]]:  #  List[Tuple[str, str]]:
        """
        see string_to_dict for single use
        парсит значение 'attractive-> привлекательный\nsmoky-> дымчатый\ntarry-> смолистый\nruby/purple coloured-> рубиново-фиолетовый цвет'
        в словарь {'attractive': 'привлекательный', ...}
        """

        def replace_lemmas(
            source: List[Tuple[str, str]], lemma: Dict[str, str]
        ) -> List[Tuple[str, str]]:
            """
            заменяет второй элемент кортежа леммой
            """
            get_lemma = lemma.get
            return [(a, get_lemma(b)) for a, b in source]

        def check_dream(key: str, value: str, origin: Set[str]) -> Tuple[str, str]:
            """
            ПРОВЕРКА ЕСЛИ МОДЕЛЬ ПЕРЕПУТАЛА МЕСТАМИ ЯЗЫКИ
            меняем местами key и value
            если фантазия то None, None
            """
            if len(set(key.split()) & origin) == 0:  # языки перепутаны в origin нет key
                # logger.error(f"1. wrong original word: {key=} / {value} : {origin=}")
                key, value = value, key
                if (
                    len(set(key.split()) & origin) == 0
                ):  # модель нафантазировала - value тоже нет в original
                    # logger.error(f"фантазия llm {origin=}, {key=} {value=}")
                    key, value = None, None
            return key, value

        result: List[Tuple[str, str]] = []
        splitter: str = "->"
        # если списки одинковой длины - метка для проверки и преобраование оригиналов в Tuple[Set[str],...]
        if check := len(original_list) == len(
            text_list
        ):  # если длина списков совпадает - проверка производится
            set_origin: Tuple[Set[str], ...] = tuple(
                split_to_alphanumeric(original, "-") for original in original_list
            )
        else:
            set_origin = ("",) * len(text_list)  # если длины списков разные

        for text, origin in zip(text_list, set_origin):
            try:
                text = text.replace("'", "")
            except Exception as e:
                logger.error(f"{text=}, {e=}")
            m = 0
            for line in text.lower().strip().split("\n"):
                # Отрезаем ведущий дефис и пробелы, затем делим по первому двоеточию
                try:
                    # logger.info(f"{line=}")
                    if splitter not in line:  # строка собрана с ошибкой / пустая
                        continue
                    key, value = [
                        item.strip() for item in line.lstrip("- ").split(splitter, 1)
                    ]
                    # logger.info(f"{key=} {value=}")
                    # ПРОВЕРКА ЕСЛИ МОДЕЛЬ ПЕРЕПУТАЛА МЕСТАМИ ЯЗЫКИ
                    if check:
                        key, value = check_dream(key, value, origin)
                    if key and value:
                        result.append((key, value))
                    m += 1
                except Exception as e:
                    logger.error(f'ошибка преобразования string_to_dict. "{line}"')
        translate_list: Set = set(a for _, a in result)
        resp: dict = lemmatize_batch(translate_list) or {}
        # if resp:  # не получиловь лемматизировать результат
        #     return []
        result = replace_lemmas(result, resp)
        return convert_tuple_dict_set(result)

    # 0.0 Этап сборки общих параметров (prompts, proptions, поля для данных, словари aho_corasock

    @classmethod
    async def tier2_analyze(
        cls,
        rows: Result,
        data: RequestParamsSchemaAdv,
        openai_client: AsyncOpenAI,
        sem: asyncio.Semaphore,
    ) -> Tuple[Dict[str, Set[str]], int, List[int]]:
        """
        массовый анализ переводов, выявление сложностей перевода
        return List[Tuple[origin, translate]], last_id
        """
        tmp: Union[Tuple[List[Tuple[str, str, str]], int, List[int]], None] = (
            cls.prepare_vllm_analyse(rows, data)
        )
        resp, last_id, ids = tmp
        if not last_id:  # если записи закончились - сигнал на прерывание
            return tmp
        # resp: List[origin: str, destin: str, helpers: str]
        batch_data = [cls.make_chat_message_analyse(data, r) for r in resp]
        # длинный vllm
        result2: Tuple[Union[dict, str], ...] = await cls.repository.__send_batch__(
            openai_client, batch_data, sem, cls.analyse_chat_response
        )
        origin_list = [a for a, b, c in resp]
        return cls.analyse_string_to_dict(result2, origin_list), last_id, ids

    @classmethod
    async def tier2_translate(
        cls,
        rows: Result,
        data: RequestParamsSchemaAdv,
        openai_client: AsyncOpenAI,
        sem: asyncio.Semaphore,
    ) -> Tuple[None, None, None] | Tuple[List[str], int, List[int]]:
        """
        массовый анализ переводов, выявление сложностей перевода
        return List[Tuple[origin, translate]], last_id
        """
        last_id: int
        ids: List[int]
        tmp: Union[Tuple[List[Tuple[str, str, str]], int, List[int]], None] = (
            cls.prepare_vllm_translate(rows, data)
        )
        resp, last_id, ids = tmp
        if not last_id:  # если записи закончились - сигнал на прерывание
            return None, None, None
        # resp: List[origin: str, destin: str, helpers: str]
        batch_data = [cls.make_chat_message_analyse(data, r) for r in resp]
        # длинный vllm: список переводов List[str]
        result2: List[str] = await cls.repository.__send_batch__(
            openai_client, batch_data, sem, cls.analyse_chat_response
        )
        if result2:
            return (
                result2,
                last_id,
                ids,
            )

        return None, None, None
        # return cls.analyse_string_to_dict(result2, origin_list), last_id, ids

    @classmethod
    async def _get_common_data_(
        cls,
        field_name: str,
        session: TrackedAsyncSession,
        *args: NewInputSchema,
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
            session, *args
        )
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
    @log_progress(every_percent=5, unit="зап", sleep_between=0.01)
    async def __pg_batching__(
        cls,
        openai_client: AsyncOpenAI,
        data: RequestParamsSchemaAdv,
        tier2,
        tier3,
        sem: asyncio.Semaphore,
        query: Select,
        last_id: Union[int, None] = None,
    ):
        """
        асинхронный неблокирующий конвейер -> запрос в pg -> ответ -> запрос в vllm -> ответ -> сохранение в pg
        с логированием
        """
        chunk_size = cls.chunk_size_corellated
        while True:
            # tier 1: get data for
            async with db_manager.session_maker() as session:
                rows: Result = await cls.repository.__fetch_chunk__(
                    session, last_id, query, chunk_size
                )
                # rows: Result = await cls.__fetch_chunk__(session, last_id, query)
            # tier 2: rows processing
            response, last_id, ids = await tier2(rows, data, openai_client, sem)
            if not last_id:
                return
            ids, response = cls.split_ok(ids, response)
            # tier 3: rows processing
            async with db_manager.session_maker() as session:
                res: bool = await tier3(response, session, data, ids)
            yield len(response)

    @staticmethod
    def split_ok(ids, results):
        """удаление ошибочных записей"""
        ok = [(i, r) for i, r in zip(ids, results) if not isinstance(r, BaseException)]
        err = [(i, r) for i, r in zip(ids, results) if isinstance(r, BaseException)]
        if err:
            logger.error(f"ошибки vllm server: {err}")
        return [i for i, _ in ok], [r for _, r in ok]

    @classmethod
    def __get_hints_translator__(
        cls, phrase: str, translator_auto: ahocorasick.Automaton
    ) -> str:
        """
        получение подсказок для перевода.
        """

        translation_hints = get_translations_with_aho(phrase, translator_auto)
        hints_str = hints_prepaire(translation_hints)
        return hints_str

    @staticmethod
    def parse_llm_response(text: str) -> dict:
        """ """
        _, _, rest = text.partition("<result>\n")
        result, _, _ = rest.partition("\n</result>")
        return result
        # return {n: val for n, val in enumerate(result.split("\n"))}

    @classmethod
    def useful_test_converter(cls, result: dict):
        """
        конвертирует словарь в плоский словарь с необходимой информацией
        для тестовых опций
        """
        result_dict = {
            "content": get_nested2(result, "choices", 0, "message", "content"),
            "finish_reason": get_nested2(result, "choices", 0, "finish_reason"),
            "execution_time_second": get_nested2(result, "execution_time_second"),
            "tokens_per_second": get_nested2(result, "tokens_per_second"),
            "prompt_tokens": get_nested2(result, "usage", "prompt_tokens"),
            "completion_tokens": get_nested2(result, "usage", "completion_tokens"),
        }
        return result_dict

    @classmethod
    def useful_tranlate_converter(cls, result: dict, data: Tuple[str, str, str]):
        """
        конвертирует словарь в плоский словарь с необходимой информацией
        для тестовых опций
        """
        result_dict = {
            "original": data[0],
            "content": get_nested2(result, "choices", 0, "message", "content"),
            "finish_reason": get_nested2(result, "choices", 0, "finish_reason"),
            "execution_time_second": get_nested2(result, "execution_time_second"),
            "tokens_per_second": get_nested2(result, "tokens_per_second"),
            "prompt_tokens": get_nested2(result, "usage", "prompt_tokens"),
            "completion_tokens": get_nested2(result, "usage", "completion_tokens"),
            "hints": hints_parse(data[2]) if data[2] else None,
        }
        return result_dict

    @classmethod
    async def __update_translate_helper__(
        cls,
        result2: Dict[str, Set[str]],  # кандидаты в новые слова
        # translator_auto: ahocorasick.Automaton,
        session: TrackedAsyncSession,
        data: RequestParamsSchemaAdv,
        ids: List[int],  # список ids
    ) -> bool:
        """
        Обновление словаря сложных слов
        0. обновление существующих (добавление варианта перевода
        1. добавление новых пар
        Маркировка обработанных записей в исходной таблице (список ids + список полей)
        """
        # 'ru', 'en'
        origin, destin = (
            data.origin_lang.iso,
            data.destin_lang.iso,
        )
        field_destin = data.field_destin
        wtm: str = cls.lemma_watermark  # lemma watermark
        repository = TranslateHelperRepository
        # обновление TranslateHelper
        result = await repository.upsert_translate_helpers(
            session, origin, destin, result2
        )
        # расстановка watermarks
        rcount = await cls.repository.add_watermark(ids, wtm, session, field_destin)
        logger.info(f"{rcount} records analyzed")
        return result

    @classmethod
    async def __update_translate__(
        cls,
        result2: List[str],
        session: TrackedAsyncSession,
        data: RequestParamsSchemaAdv,
        ids: List[int],  # список ids
    ) -> bool:
        """
        Обновление поля переводов
        0. обновление существующих (добавление варианта перевода
        1. добавление новых пар
        Маркировка обработанных записей в исходной таблице (список ids + список полей)
        """
        field_name = data.field_destin.key
        wtm: str = cls.watermark
        # add watermark
        func = add_wtm
        result_wtm = (func(txt) for txt in result2)
        data: Tuple[int, str] = tuple(zip(ids, result_wtm))
        jprint(data)
        logger.critical(f"{ids=} reindexation")
        # row_count = await cls.repository.bulk_update_field_pg(
        #     session, cls.model, field_name, data, chunk_size=len(ids), commit=True
        # )
        # if row_count and row_count > 0:
        # запуск индексации в background
        # await cls.pre_run_background_task(ids, 1, session=session)
        # logger.info(f"обновлено {row_count} записей")
        return True

    @classmethod
    async def tier_1_translate(
        cls,
        session: TrackedAsyncSession,
        openai_client: AsyncOpenAI,
        request_params: RequestParamsSchemaAdv,
        id: int = None,
    ) -> List[Dict]:
        """
        первый этап - перевод текста
        """
        # получение select id, field_origin, field_destin
        query = cls.get_translate_query(request_params, id)
        response: Result = await session.execute(query)
        # prepare for vllm request далее кастомный метод для обработки и подготовки словаря для загрузки в vllm
        # List[origin, translate, hints], last_id, ids
        # translate value is empty for translate (оставлено для совместимости с анализом переводов и проверки)

        # [(original, translate, hints)], last_id, ids
        resp, *_ = cls.prepare_vllm_translate(response, request_params)

        result2 = []
        for data in resp:
            # data: origin, translate, hints: str - ДЛИНА resp ВСЕГДА 1 ДЛЯ ТЕСТОВОГО РЕЖИМА
            # request_params + loaded data = prompt for  vllm
            inst_dict: dict = cls.make_chat_message_analyse(request_params, data)
            # apply vllm
            chat_complete: dict = await cls.test_convert_chat_response(
                inst_dict, openai_client
            )
            useful_result = cls.useful_tranlate_converter(chat_complete, data)
            result2.append(useful_result)
        return result2

    @classmethod
    async def tier_2_spellcheking(
        cls,
        session: TrackedAsyncSession,
        openai_client: AsyncOpenAI,
        request_params: RequestParamsSchemaAdv,
        id: int = None,
    ) -> Dict:
        """
        проверка нативности перевода
        подсказки: content
        переаод:   translate
        system prompt: message[0].content
        user prompt:   message[1].comtent
        """
        translate: str = request_params.translate
        original: str = request_params.original
        # original: str = request_params.original
        data = (request_params.translate, "", request_params.content)
        inst_dict: dict = cls.make_chat_message_analyse(request_params, data)
        chat_complete: dict = await cls.test_convert_chat_response(
            inst_dict, openai_client
        )
        result: str = get_nested2(chat_complete, "choices", 0, "message", "content")
        logger.critical(result)
        revised_translate = cls.parse_llm_response(result)
        res_dict: dict = zip(
            ("original", "translate", "final_res"),
            (original, translate, revised_translate),
        )
        # res_dict["translate_rev"] = translate_rev

        return res_dict

    @classmethod
    async def __get_prompts__(
        cls,
        session: AsyncSession,
        proption: str = None,
        system_prompt: str = None,
        user_prompt: str = None,
    ) -> Tuple[str, str, dict]:
        """
        возвращает промпты
        """
        proption = proption or settings.TRANSLATOR_PROPTION
        system_prompt = system_prompt or settings.TRANSLATOR_SYSTEM_PROMT
        user_prompt = user_prompt or settings.TRANSLATOR_USER_PROMPT
        prop_repo, system_repo, user_repo = (
            ProptionRepository,
            PromptRepository,
            WriterRuleRepository,
        )
        proption_dict: dict = await prop_repo.get_proption(proption, session)
        system_str: str = await system_repo.get_role(system_prompt, session)
        user_str = await user_repo.get_user_prompt(user_prompt, session)
        return system_str, user_str, proption_dict

    @classmethod
    async def simple_translate(
        cls,
        session: AsyncSession,
        openai_client: AsyncOpenAI,
        query: str,
        lang: str = "English",
        proption_name: str = None,
        system_prompt_name: str = None,
        user_prompt_name: str = None,
    ):
        """
        просто перевод текста
        query: текст
        lang: языка на который нужно перевсети текст (язык оригинала определяяется автоматически)
        proption_name: имя записи настроек
        system_prompt_name: имя системного промпта (системные промты без placeholders)
        user_prompt_name: имя user_prompt (эти промпты с placeholders)
        """
        # получение промтов и настроек
        system_prompt, user_prompt, proption = await cls.__get_prompts__(
            session, proption_name, system_prompt_name, user_prompt_name
        )
        # placeholders for user prompt
        placeholders: dict = {
            "phrase": query,
            "lang_dest": lang,
        }
        content = user_prompt.format(**placeholders)

        # messages: dict = {"messages": [system_prompt, content]}
        messages: dict = {
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
            "model": "/model",
        }
        proption_validated = ProptionSchema.model_validate(proption).model_dump()
        request_params_dict: dict = {**proption_validated, **messages}
        # logger.pretty(request_params_dict)
        result = await cls.vllm_repository.__chat_vllm__(
            request_params_dict, openai_client
        )
        if isinstance(result, dict):
            tmp = result.get("choices")[0]["message"]["content"]
        return tmp

    @classmethod
    async def simple_search(
        cls, session: AsyncSession, openai_client: AsyncOpenAI, query: str
    ) -> str:
        """
        переводит запрос на англ и возвращает "перевод. оригинал"
        """
        translate = await cls.simple_translate(session, openai_client, query)
        return f"{translate}. {query}."
