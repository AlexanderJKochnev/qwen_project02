# app.core.services.translate_service.py
"""
service layer for translation service
"""

import asyncio
import time
from itertools import batched
from typing import Any, Dict, List, Sequence, Set, Tuple, Type, Union

import ahocorasick
import orjson
from loguru import logger  # noqa: F401
from openai import AsyncOpenAI
from sqlalchemy import func, Row, select, Select, update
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

    model: ModelType
    repostory: Repository
    SEP: str = "\x00"  # безопасный разделитель
    BATCH_SIZE: int = settings.LEMMA_BATCH_SIZE  # подбирается под лимит контекста vllm
    translate_helper_repository: TranslateHelperRepository
    butcher: list = []
    watermark = settings.watermark
    lemma_watermark = settings.watermark_lemma
    error_watermark = settings.watermark_third

    @classmethod
    async def get_params(
        cls,
        data: Union[TranslateInput, AnalyseBulk, InputSchema],
        session: AsyncSession,
    ) -> RequestParamsSchema:
        """
        загрузка параметров для настройки
        Proption
        System Prompt
        User Prompt (with placeholders)
        возвращает VLLMInputSchema c placeholder
        0. __get_system_prompt__
        1. __get_user_prompt__
        2. __get_proptions__

        """
        system_prompt: SystemMessage = data.system_prompt
        data.system_prompt.content: str = await cls.__get_system_prompt__(
            system_prompt, session
        )
        user_prompt: UserMessage = data.user_prompt
        data.user_prompt.content: str = await cls.__get_user_prompt__(
            user_prompt, session
        )
        # 3. params: str
        proption: ProptionSchema = await cls.__get_proptions__(data.params, session)
        # 4. build structure RequestParamsSchema
        messages: dict = {"messages": [system_prompt, user_prompt]}
        # request_params = proption.model_dump(mode="json")
        # request_params["messages"] = [system_prompt, user_prompt]

        result: RequestParamsSchema = RequestParamsSchema(
            **messages, **proption.model_dump(mode="json")
        )
        return result

    @classmethod
    async def __get_prompts__(cls, names: list, session, type: str) -> dict:
        """
        DELETE
        get list of prompts by names
        names: list список имен промтов
        type: System, User, Proption
        return: dict {name: prompt}
        """
        repositories: dict = {
            "System": PromptRepository,
            "User": WriterRuleRepository,
            "Proption": ProptionRepository,
        }

        repository: Union[
            PromptRepository, WriterRuleRepository, ProptionRepository
        ] = repositories.get(type)
        if repository:
            return await repository.get_prompts(names, session)

    @classmethod
    async def __get_system_prompt__(
        cls, data: SystemMessage, session: AsyncSession
    ) -> str:
        """get system prompt by name"""
        role: str = data.content
        repository = PromptRepository
        return await repository.get_role(role, session)

    @classmethod
    async def __get_user_prompt__(cls, data: UserMessage, session: AsyncSession) -> str:
        """get user prompt by name"""
        role: str = data.content
        repository = WriterRuleRepository
        return await repository.get_user_prompt(role, session)

    @classmethod
    async def __get_proptions__(
        cls, proption_name: str, session: AsyncSession
    ) -> ProptionSchema:
        """
        получение proption
        """
        params_repository = ProptionRepository
        proption_dict: dict = await params_repository.get_proption(
            proption_name, session
        )
        # валидируем
        return ProptionSchema.model_validate(proption_dict)

    @classmethod
    async def __get_languages__(
        cls, data: LanguagePair, session: AsyncSession
    ) -> LanguagePairOut:
        """
        получение языков
        """
        language: dict = data.model_dump(mode="json")
        lang_repository = ISOLanguageRepository
        lang_dict: dict = await lang_repository.get_langs(
            set(language.values()), session
        )
        # {Russian: ('_ru', 'ru'), ...}
        language: dict = {
            key: {
                "name": val,
                "suff": lang_dict.get(val)[0],
                "iso": lang_dict.get(val)[1],
            }
            for key, val in language.items()
        }
        return LanguagePairOut.model_validate(language)

    @classmethod
    async def get_ahocorasick(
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
    async def upd_ahocorasick(
        cls, data: Union[LanguagePairOut, Tuple[str, str]], session: AsyncSession
    ) -> Tuple[ahocorasick.Automaton, ahocorasick.Automaton]:
        """
        обновление словарей ahocorasick
        """
        if isinstance(data, LanguagePairOut):
            lang_origin = data.origin_lang.iso
            lang_destin = data.destin_lang.iso
        else:
            lang_origin, lang_destin = data
        # словарь очистки о мусора
        cleaner_auto: ahocorasick.Automaton = await refresh_extractor(
            "cleaner", session, {"shit": True}
        )
        task_type: str = f"translator_{lang_origin}_{lang_destin}"
        db_filter: dict = {"shit": False, "origin": lang_origin, "destin": lang_destin}
        translator_auto: ahocorasick.Automaton = await refresh_extractor(
            task_type, session, db_filter
        )
        return cleaner_auto, translator_auto

    @classmethod
    def clear_text(cls, phrase: str, cleaner_auto: ahocorasick.Automaton) -> str:
        """
        очистка текста от мусора
        """
        result = clean_text_with_aho(phrase, cleaner_auto)
        return result

    @classmethod
    def get_hints_translator(
        cls, phrase: str, translator_auto: ahocorasick.Automaton
    ) -> str:
        """
        получение подсказок для перевода.
        """

        def hints_prepaire(hints: dict) -> str:
            """
            преобразует словарь подсказок в текстовую форму
            """
            if not hints:
                return ""

            lines = ["\n"]
            for word, translation_set in hints.items():
                variants = " or ".join(f"'{t}'" for t in sorted(translation_set))
                # lines.append(f"- '{word}': can be translated as {variants}")
                lines.append(f"- '{word}' -> {variants}")
            hints_str = "\n".join(lines)
            return hints_str

        translation_hints = get_translations_with_aho(phrase, translator_auto)
        hints_str = hints_prepaire(translation_hints)
        return hints_str

    # 1. -----------------
    @classmethod
    def __translate_user_prompt_rendering__(
        cls,
        txt: str,
        translation_hints,
        language: LanguagePairOut,
        data: TranslateInput,
    ):
        """
        подготовка первого user_prompt - замена placeholders на актуальные значения
         1. "{phrase}": текст оригинала
         2. {lang} : язык перевода
         3. {translation_hints}
        """
        return txt.format(
            phrase=data.original,
            lang=language.destin_lang.name,
            translation_hints=translation_hints,
            drink=data.drink,
        )

    @classmethod
    def __analysis_user_prompt_rendering__(
        cls, txt: str, translation_hints, language: LanguagePairOut, data: AnalyseBulk
    ):
        """
        замена placeholders на актуальные значения
         1. "{phrase}": текст оригинала
         2. {lang_origin} : язык оригинала
         3. {translation_hints}
         4. {translate}: текст перевода
         5. {lang_dest}: язык перевода
        """
        return txt.format(
            phrase=data.original,
            translate=data.translate,
            lang_origin=language.origin_lang.name,
            translation_hints=translation_hints,
            lang_dest=language.destin_lang.name,
        )

    def user_prompt_rendering(self, txt: str, **kwargs):
        """
        универсальный рендеринг user_prompt
        на входе kwargs словарь {placeholder: value}
        """
        return txt.format(**kwargs)

    # 2. -----------------

    @classmethod
    async def run_translate(
        cls,
        request_params: RequestParamsSchema,
        data: TranslateInput,
        openai_client: AsyncOpenAI,
    ):
        """
        запуск перевода с таймером !!!
        """
        request_params_dict = request_params.model_dump(mode="json")
        start_ms = time.time() * 1000
        gpu_start = time.time() * 1000
        # Вызываем chat.completions вместо completions
        response = await openai_client.chat.completions.create(**request_params_dict)
        # logger.critical(
        #     "----------response--openai_client.chat.completions.create(**request_params_dict)--"
        # )
        # jprint(response)
        gpu_end_ms = time.time() * 1000
        gpu_duration_sec = (gpu_end_ms - gpu_start) / 1000
        total_duration_sec = (gpu_end_ms - start_ms) / 1000

        completion_tokens = response.usage.completion_tokens

        return {
            "system_prompt": request_params.messages[0].content,
            "user_prompt": request_params.messages[1].content,
            "content": add_wtm(response.choices[0].message.content.strip()),
            "performance": {
                "total_sec": total_duration_sec,
                "gpu_s": gpu_duration_sec,
                "tokens": completion_tokens,
                "speed_tok_per_sec": round(
                    completion_tokens / max(gpu_duration_sec, 0.001), 1
                ),
            },
        }

    @classmethod
    async def run_analyse(
        cls,
        request_params: RequestParamsSchema,
        data: AnalyseBulk,
        openai_client: AsyncOpenAI,
    ):
        """
        запуск оценки перевода с таймером
        """
        request_params_dict = request_params.model_dump(mode="json")
        start_ms = time.time() * 1000
        gpu_start = time.time() * 1000
        # обращение к openai thru vllm
        response = await openai_client.chat.completions.create(**request_params_dict)

        gpu_end_ms = time.time() * 1000
        gpu_duration_sec = (gpu_end_ms - gpu_start) / 1000
        total_duration_sec = (gpu_end_ms - start_ms) / 1000

        completion_tokens = response.usage.completion_tokens
        return {
            "system_prompt": request_params.messages[0].content,
            "user_prompt": request_params.messages[1].content,
            "original": data.original,
            "translate": data.translate,
            "content": response.choices[0].message.content.strip(),
            "performance": {
                "total_sec": total_duration_sec,
                "gpu_s": gpu_duration_sec,
                "tokens": completion_tokens,
                "speed_tok_per_sec": round(
                    completion_tokens / max(gpu_duration_sec, 0.001), 1
                ),
            },
            "params": data.params,
        }

    @classmethod
    async def run_analyse2(
        cls,
        request_params: RequestParamsSchemaAdv,
        openai_client: AsyncOpenAI,
    ) -> Dict[str, Any]:
        """
        запуск оценки перевода с таймером
        """
        request_params_dict = request_params.model_dump(
            mode="json", include=set(RequestParamsSchema.model_fields)
        )
        start_ms = time.time() * 1000
        gpu_start = time.time() * 1000
        # обращение к openai thru vllm
        response = await openai_client.chat.completions.create(**request_params_dict)

        gpu_end_ms = time.time() * 1000
        gpu_duration_sec = (gpu_end_ms - gpu_start) / 1000
        total_duration_sec = (gpu_end_ms - start_ms) / 1000
        completion_tokens = response.usage.completion_tokens
        return {
            "system_prompt": request_params.messages[0].content,
            "user_prompt": request_params.messages[1].content,
            "original": request_params.original,
            "translate": request_params.translate,
            "content": response.choices[0].message.content.strip(),
            "performance": {
                "total_sec": total_duration_sec,
                "gpu_s": gpu_duration_sec,
                "tokens": completion_tokens,
                "speed_tok_per_sec": round(
                    completion_tokens / max(gpu_duration_sec, 0.001), 1
                ),
            },
            # "params": request_params,
        }

    # 3. ---------------

    @classmethod
    def string_to_dict(cls, data: dict, original: str = None) -> dict:
        """
        парсит значение content в словарь
        """
        result: dict = {}
        if isinstance(data, dict):
            text: str = data.get("content")
        else:
            text: str = data
        text = text.replace("'", "")
        m = 0
        for line in text.strip().split("\n"):
            # Отрезаем ведущий дефис и пробелы, затем делим по первому двоеточию
            try:
                key, value = line.lstrip("- ").split("->", 1)
                if original and value in original:
                    logger.warning(f"{value=}, {original}")
                    key, value = value, key
                result[key.strip()] = value.strip()
                m += 1
            except Exception as e:
                logger.error(f'ошибка преобразования string_to_dict. "{line}"')
        # data["content"] = result
        return result

    @classmethod
    def _str_to_dict_(cls, text: str) -> dict:
        """
        парсит значение content в словарь
        """
        try:
            result = {}
            text = text.replace("'", "")
            m = 0
            for line in text.strip().split("\n"):
                # Отрезаем ведущий дефис и пробелы, затем делим по первому двоеточию
                try:
                    key, value = line.lstrip("- ").split("->", 1)
                    result[key.strip()] = value.strip()
                    m += 1
                except Exception as e:
                    logger.error(f'ошибка преобразования string_to_dict. "{line}"')
            return result
        except Exception as e:
            logger.error(f"_str_to_dict_. {e}")
            return None

    @staticmethod
    def list_to_text(hints: list) -> str:
        """
        преобраует лист в текстовую форму для промпта
        """
        if not hints:
            return ""

        lines = ["\n"]
        for word in hints:
            lines.append(f"- '{word}'")
        hints_str = "\n".join(lines)
        return hints_str

    # ---START lemmatization---
    @classmethod
    async def lemmatization(
        cls,
        source: Union[dict, str],  # словарь: phrase: translated_prase
        data: Union[TranslateInput, AnalyseBulk, InputSchema],  # структура с языками
        session: TrackedAsyncSession,
        openai_client: AsyncOpenAI,
    ) -> Union[dict, None]:
        """
        приведение слов/выражений к начальной форме
        (пока на русском языке потом остальные)
        source: {id: word}
        return: {id: word_lemmatized}
        -> заполнить TranslateInput
        --> original:
        --> params: cold
        --> language: (два языка origin/translate)
        --> drink: dump
        --> system_prompt:
        --> user_prompt:
        -> передать в single_translate
        -> получить результат и обработать result.content
        """
        # source = dict(list(source.items())[0:7])

        # 0. поиск prompt
        def list_to_text(hints: list) -> str:
            """
            преобраует лист в текстовую форму для промпта
            """
            if not hints:
                return ""

            lines = ["\n"]
            for word in hints:
                lines.append(f"- '{word}'")
            hints_str = "\n".join(lines)
            return hints_str

        if 1 == 1:
            # try:
            system_prompt = SystemMessage(content=settings.LEMMA_RUS_SYSTEM_PROMPT)
            user_prompt = UserMessage(content=settings.LEMMA_RUS_USER_PROMPT)
            if not all((system_prompt, system_prompt)):
                return None
            original: str = list_to_text(list(source.values()))
            data_dict = data.model_dump(mode="json")
            # data2 = TranslateInput(**data.model_dump(mode="json"))
            data_dict["original"] = original
            data_dict["system_prompt"] = system_prompt
            data_dict["user_prompt"] = user_prompt
            data2 = TranslateInput(**data_dict)
            response: dict = await cls.single_translate(data2, session, openai_client)
            # response: dict = await cls.run_translate(data2, openai_client)
            # logger.warning(f"{response=}")
            result: dict = cls.string_to_dict(response)
            # result = response.get("content")
            for key, val in source.items():
                source[key] = result.get(val, val)
            return source
        """
        except Exception as e:
            logger.error(f"TranslateService.lemmatization error: {e}")
            return None
        """

    # ---END lemmatization---

    @staticmethod
    def get_inputschema_structure(language: LanguagePair) -> InputSchema:
        """
        собирает структуру  InputSchema для анализа словоформ и приведения их в начальную форму
        """
        # system_prompt = settings.TRANSLATE_ANALYSER_SYSTEM_PROMPT
        # user_prompt = settings.TRANSLATE_ANALYSER_USER_PROMPT
        system_prompt = SystemMessage(content=settings.TRANSLATE_ANALYSER_SYSTEM_PROMPT)
        user_prompt = UserMessage(content=settings.TRANSLATE_ANALYSER_USER_PROMPT)
        params = "cold"  # перенести потом в .env
        return InputSchema(
            language=language,
            params=params,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )

    # ------analyse_translate2---------------------

    @classmethod
    async def __vllm_analyse__(
        cls,
        tier: RequestParamsSchemaAdv,
        original: str,
        translate: str,
        translation_hints: str,
        openai_client: AsyncOpenAI,
    ) -> Dict[str, Any]:
        """
        заполнение промпта и запрос в vllm.
        """
        tier1 = tier.model_copy(deep=True)
        tier1.original = original
        tier1.translate = translate
        user_prompt: str = tier1.messages[1].content
        placeholders: dict = {
            "phrase": original,
            "translate": translate,
            "lang_origin": tier1.origin_lang.name,
            "lang_dest": tier1.destin_lang.name,
            "translation_hints": translation_hints,
        }
        tier1.messages[1].content = user_prompt.format(**placeholders)
        # 11. запрос в vllm
        response = await cls.run_analyse2(tier1, openai_client)
        # 12. обработка результата
        content: dict = cls.string_to_dict(response, original)
        response["content"] = content
        return content

    @classmethod
    async def __lemmatization__(
        cls, content: dict, tier: RequestParamsSchemaAdv, openai_client: AsyncOpenAI
    ) -> dict:
        """
        второй этап анализа переводов - лемматизация фраз и выражений на русском языке
        """
        tier2 = tier.model_copy(deep=True)
        user_prompt: str = tier2.messages[1].content
        source: List[Tuple[str, ...]] = list(batched(content.values(), 10))
        result: dict = {}
        for iter in source:
            original: str = cls.list_to_text(iter)
            placeholders: dict = {"phrase": original}
            tier2.messages[1].content = user_prompt.format(**placeholders)
            response = await cls.run_analyse2(tier2, openai_client)
            content1: dict = cls.string_to_dict(response)
            result.update(content1)
        return {key: result.get(val, val) for key, val in content.items()}

    @classmethod
    async def __get_params__(cls, session: TrackedAsyncSession, *args: NewInputSchema):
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
        # tmp = (x.model_dump(exclude_none=True, exclude_unset=True) for x in data)

        request_params_schema_adv: List[RequestParamsSchemaAdv] = []
        for item in args:
            system_prompt: SystemMessage = SystemMessage(
                content=get_nested2(dd, "system_prompt", item.system_prompt)
            )
            user_prompt: UserMessage = UserMessage(
                content=get_nested2(dd, "user_prompt", item.user_prompt)
            )
            messages: dict = {"messages": [system_prompt, user_prompt]}

            proption: dict = get_nested2(dd, "proption", item.proption)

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

    # ------analyse_translate2 END---------------------

    @classmethod
    async def analyse_translate(
        cls,
        id: int,
        data: InputSchema,
        session: AsyncSession,
        openai_client: AsyncOpenAI,
    ) -> Union[dict, None]:
        """
        запуск простой одиночой задачи на анализ качественного перевода
        на выходе список трудных слов
        два этапа
        I. поиск трудностей перевода
        II. лемматизация

        0. get_params
        1. __get_languages__
        2. get_ahocorasick
        3. __get_origin_translate__
        4. clear_text


        0. получение пары языков
        1. определение полей для загрузки
        2. загрузка переводов
        3. формирование user prompt
        4. формирование настроек
        5. запрос
        """

        # получение структуры RequestParamsSchema с пласхолдерами
        result: RequestParamsSchema = await cls.get_params(data, session)

        # получение данных для замены пласхолдеров
        # 0. получение пары языков
        languages: LanguagePairOut = await cls.__get_languages__(data.language, session)
        # 5. load ahocoracick
        cleaner_auto, translator_auto = await cls.get_ahocorasick(languages, session)
        # 6. определение полей для загрузки (по умолчанию 'description')

        original, translate = await cls.__get_origin_translate__(id, languages, session)
        if len(original.strip()) == 0 or len(translate.strip()) == 0:
            logger.critical("nothing to compaire")
            return

        # 7. очистка от мусора
        original = cls.clear_text(original, cleaner_auto)
        translate = cls.clear_text(translate, cleaner_auto)

        data = AnalyseBulk(
            # data,
            **data.model_dump(mode="json"),
            original=original,
            translate=translate,
        )

        # 8. получение подсказок Dict[str, set]
        translation_hints: str = cls.get_hints_translator(original, translator_auto)
        user_prompt: str = result.messages[1].content
        result.messages[1].content = cls.__analysis_user_prompt_rendering__(
            user_prompt, translation_hints, languages, data
        )

        response: dict = await cls.run_analyse(result, data, openai_client)
        content = cls.string_to_dict(response)
        lemma = await cls.lemmatization(
            content,
            data,
            session,
            openai_client,
        )
        if lemma:
            response["content"] = lemma
        return response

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
    async def __translate_analys_load_data__(
        cls,
        fields: Tuple[InstrumentedAttribute, InstrumentedAttribute],
        session: TrackedAsyncSession,
        ids: Union[List[int], None],
    ) -> Tuple[Row[Tuple[int, str, str]]]:
        """
        загрузка данных для анализа перевода
        """
        original_field, translated_field = fields
        model = cls.model
        query = select(model.id, *fields).where(
            translated_field.is_not(None), original_field.is_not(None)
        )
        if ids:  # если есть ids - загружает ids
            query = query.where(model.id.in_(ids))
        else:  # если ids None загружает все непомеченные ватермаркой записи
            query = query.where(
                ~translated_field.endswith(cls.lemma_watermark),
                ~translated_field.endswith(cls.watermark),
            )
        response = await session.execute(query)
        result: Tuple[Row[Tuple[int, str, str]]] = response.all()
        return result

    @classmethod
    async def __get_origin_translate__(
        cls,
        id: int,
        languages: Union[LanguagePairOut, RequestParamsSchemaAdv],
        session: AsyncSession,
        field_pref: str = "description",
    ) -> Row[Tuple[str, ...]]:
        """
        получение оригинала и перевода для оценки
        0. определение полей
        1. загрузка из  базы данных
        """
        model = cls.model
        fields_name: List[str] = [
            f"{field_pref}{suffix}"
            for suffix in (languages.origin_lang.suff, languages.destin_lang.suff)
        ]
        fields: List = [getattr(model, field_name) for field_name in fields_name]
        query = select(*fields).where(model.id == id)
        resp = await session.execute(query)
        # {description: description_ru}
        # result: dict = dict(resp.all())
        result = resp.all()[0]
        return result

    @classmethod
    @background_unique_with_async
    async def run_translate_analysis(
        cls,
        *,
        session: TrackedAsyncSession,
        openai_client: AsyncOpenAI,
        language: LanguagePair,
        app_state: State = None,
    ):
        """
        нормализует TranslateHelper
        0. определяем промпты, proption, language
        1. создаем структуру InputSchema
        2. Получение данных для лемматизации
        в цикле
        3. получаем данные для перевода
        4. передаем через семафор в vllm
        5. получаем пары терминов
        6. bulk update_or_create to TranslateHelper
        """
        # 1. создаем структуру InputSchema
        data: InputSchema = cls.get_inputschema_structure(language)
        # 2. получение данных для лемматизации
        rows: Sequence[Row[tuple[Any, Any, Any]]] = await cls.get_translate_helper(
            TranslateHelper, session
        )
        # отбор уникальных записей из TranslateHelper
        pairs_list: Union[Set[Tuple[str, str]], None] = cls.get_translate_helper_tier2(
            rows
        )
        if not pairs_list:
            return None
        key_map = cls.get_key_map(pairs_list, cls.SEP)
        if not key_map:
            return None
        replace_map = await cls.batch_lemmatisation(
            key_map, data, session, openai_client
        )
        result = await cls.update_translate_helper(
            session=session, rows=rows, replace_map=replace_map
        )
        # обновление ahocorasick
        translate_helper_repository = TranslateHelperRepository
        await translate_helper_repository.refresh_corasick(session)
        return

    @classmethod
    async def get_translate_helper(
        cls, model: Type[ModelType], session: TrackedAsyncSession
    ) -> Union[Sequence[Row[tuple[Any, Any, Any]]], None]:
        """
        получаем данные из TranslateHelper
        """
        # 1) тянем только нужные колонки — без оверхеда
        rows = (
            await session.execute(
                select(model.id, model.word, model.drow).where(
                    model.destin == "ru", model.created_at != model.updated_at
                )
            )
        ).all()

        if not rows:
            return
        return rows

    @classmethod
    def get_translate_helper_tier2(
        cls, rows: Sequence[Row[tuple[Any, Any, Any]]]
    ) -> set[tuple[str, str]]:
        """
        отбор уникальных записей из TranslateHelper
        """
        # 2) уникальные пары (word, drow_item) по всей таблице
        unique_pairs: set[tuple[str, str]] = set()
        for _, word, drow in rows:
            if word:
                for item in drow:
                    unique_pairs.add((word, item))

        if not unique_pairs:
            return

        # 3) готовим словарь для LLM в формате {key: value}
        #    key = f"{word}\x00{item}", value = item (что лемматизировать)
        #    собираем плоский dict {key: item} — лемматизатор сам решит как
        #    обрабатывать пары; мы лишь гарантируем уникальность ключей.
        # pairs_list: set[tuple[str, str]] = list(unique_pairs)
        pairs_list: set[tuple[str, str]] = set(unique_pairs)
        # logger.warning(f"{pairs_list=}")
        return pairs_list

    @staticmethod
    def get_key_map(
        pairs_list: Set[Tuple[str, str]], SEP: str
    ) -> Dict[str, tuple[str, str]]:
        """
        #    key_map: key -> (word, original_item) для обратного разбора
        """
        key_map: Dict[str, tuple[str, str]] = {}
        for word, item in pairs_list:
            key_map[f"{word}{SEP}{item}"] = (word, item)
        return key_map

    @classmethod
    async def batch_lemmatisation(
        cls,
        key_map: Dict[str, tuple[str, str]],
        data: InputSchema,
        session: TrackedAsyncSession,
        openai_client: AsyncOpenAI,
    ) -> dict[tuple[str, str], str]:
        """
        лемматизация больших списков чанками
        """
        keys = list(key_map.keys())

        # лемматизатор принимает {слово/фраза: перевод}
        # здесь "слово/фраза" — уникальный key, "перевод" — сам item
        # (item — то, что нужно привести к начальной форме)
        lemmas: dict[str, str] = {}
        m: int = 0
        logger.warning(f"total amount of records: {len(keys)}")
        for i in range(0, len(keys), cls.BATCH_SIZE):
            batch_keys = keys[i : i + cls.BATCH_SIZE]
            batch_dict = {k: key_map[k][1] for k in batch_keys}
            # >>> вызов твоего асинхронного лемматизатора
            logger.critical("before")
            result = await cls.lemmatization(
                batch_dict,
                data,
                # session,
                openai_client,
            )
            logger.critical("after")
            # ожидаем: {key: lemma}
            lemmas.update(result)
            m += len(batch_keys)
            logger.info(f"обработано {m} записей")

        # 5) обратный маппинг (word, original_item) -> lemma
        #    + проверим, есть ли реальные изменения
        replace_map: dict[tuple[str, str], str] = {}
        for key, (word, item) in key_map.items():
            lemma = lemmas.get(key)
            if lemma and lemma != item:
                replace_map[(word, item)] = lemma

        if not replace_map:
            return None
        return replace_map

    @classmethod
    async def update_translate_helper(
        cls,
        *,
        session: TrackedAsyncSession,
        rows: Sequence[Row[tuple[Any, Any, Any]]],
        replace_map: dict,
    ):
        """
        обновление таблицы translate helper
        """
        if not replace_map:
            logger.critical("replace_map is empty")
            return
        updates: list[dict] = []
        for row_id, word, drow in rows:
            new_drow = [replace_map.get((word, item), item) for item in drow]
            if new_drow != drow:
                updates.append({"id": row_id, "drow": new_drow})

        if not updates:
            return

        # 7) bulk update — один round-trip вместо N
        await session.execute(
            update(TranslateHelper),
            updates,  # executemany
        )
        await session.commit()
        logger.success(f"TranslatedHelper table updated with {len(replace_map)}")

    @classmethod
    @log_progress(every_percent=5, unit="зап", sleep_between=0.01)
    async def __pg_batching__(
        cls,
        # session1: AsyncSession,
        openai_client: AsyncOpenAI,
        lang_names: Tuple[str, str],  # ('English', 'Russian'
        rps_data: dict,  # RequestParamsSchema.model_dump,
        origin_field: InstrumentedAttribute,
        destin_field: InstrumentedAttribute,
        # chunk_size: int,
        query: Select,
        max_concurrent: int,
        filter: Tuple,
        aho: Tuple[ahocorasick.Automaton, ahocorasick.Automaton],
    ):
        """конвейер
        __fetch_chunk__

        """
        last_id, sem = None, asyncio.Semaphore(max_concurrent)
        while True:
            # while rows := await cls.__fetch_chunk__(session, filter, last_id, query):
            async with DatabaseManager.session_maker() as session:
                rows = await cls.__fetch_chunk__(session, filter, last_id, query)
            if not rows:
                logger.critical(f"{len(cls.butcher)=}")
                jprint(cls.butcher)
                break
            last_id = rows[-1].id
            payload = [cls.__to_input__(r, lang_names, rps_data, aho) for r in rows]
            results = await cls.__send_batch__(openai_client, payload, sem)
            async with DatabaseManager.session_maker() as session:
                weight = await cls.__save__(session, rows, results)
            yield weight
            # yield await cls.__save__(session, rows, results)

    # ---- 2.1 ЧТЕНИЕ ------------------------------------------------
    @classmethod
    async def __fetch_chunk__(cls, session, filter: Tuple, last_id: int, q: Select):
        """
        запрос данных из PG
        """
        if last_id is not None:
            q = q.where(cls.model.id > last_id)
        return (await session.execute(q)).all()

    # ---- 2.2 МАППИНГ -----------------------------------------------
    @classmethod
    def __to_input__(
        cls,
        row: Tuple[int, str, str],
        languages: Tuple[str, str],
        rps_data_dict: dict,  # RequestParamsSchema.model_dump
        aho: Tuple[ahocorasick.Automaton, ahocorasick.Automaton],
    ) -> dict:
        """
        заполнение пласхолдеров словаря data_dict.messages[1].content
        phrase=data.original,
            translate=data.translate,
            lang_origin=language.origin_lang.name,
            translation_hints=translation_hints,
            lang_dest=language.destin_lang.name,
        """

        # копия шаблога rps_data_dict (иначе заполнение будет затирать предыдущие словари
        data_dict: dict = orjson.loads(orjson.dumps(rps_data_dict))
        translation_hints: str = cls.get_hints_translator(languages[0], aho[1])
        data_dict["messages"][1]["content"] = (
            data_dict.get("messages")[1]
            .get("content")
            .format(
                phrase=cls.clear_text(row[1], aho[0]),
                translate=cls.clear_text(row[2], aho[0]),
                lang_origin=languages[0],
                translation_hints=translation_hints,
                lang_dest=languages[0],
            )
        )
        return data_dict  # RequestParamsSchema(original=row.origin_field)

    # ---- 2.3 ОТПРАВКА ----------------------------------------------
    @classmethod
    async def __send_batch__(
        cls, client: AsyncOpenAI, payload: List[dict], sem: asyncio.Semaphore
    ):
        async def one(data):
            async with sem:
                response = await client.chat.completions.create(**data)
                return response

        return await asyncio.gather(*(one(d) for d in payload), return_exceptions=True)

    # ---- 2.4 ЗАПИСЬ ------------------------------------------------
    @classmethod
    async def __save__(cls, session, rows, results):
        """ """
        """
        ups = [
            val
            for res in results
            if not isinstance(res, Exception)
            and (val := cls._str_to_dict_(res.choices[0].message.content.strip()))
        ]
        """
        ups = [
            {r.id: val}
            for r, res in zip(rows, results)
            if not isinstance(res, Exception)
            and (val := cls._str_to_dict_(res.choices[0].message.content.strip()))
        ]
        cls.butcher.extend(ups)
        """
        ups = [
            {"id": r.id, "destin_field": res.choices[0].message.content.strip()}
            for r, res in zip(rows, results)
            if not isinstance(res, Exception)
        ]
        """
        if not ups:
            logger.critical(f"------SAVE {len(cls.butcher)} ------")
            jprint(cls.butcher)
            return 0
        return len(ups)
        """
        whens = {u["id"]: u["destin_field"] for u in ups}
        stmt = (
            update(cls.model)
            .where(cls.model.id.in_(whens))
            .values(
                destin_field=case(
                    whens, value=cls.model.id, else_=cls.model.destin_field
                )
            )
        )
        await session.execute(stmt)
        await session.commit()
        return len(ups)
        """

    # ----------------------------------

    @classmethod
    @background_unique_without_session__
    async def run_ahocorasick_grabber2(
        cls,
        *,
        session: TrackedAsyncSession,
        openai_client: AsyncOpenAI,
        language: LanguagePair,
        field_name: str,
        app_state: State = None,
    ):
        """
        запуск в background_tasks:
        0. создаем структуру InputSchema
        1. get language
        2. get suffix fields
        3. get columns / определение полей для анализа
        4. get filter


        1. получение списка ids для
        """

        # 0. создаем структуру InputSchema
        data: InputSchema = cls.get_inputschema_structure(language)
        # 1. get language
        async with DatabaseManager.session_maker() as session:
            languages: LanguagePairOut = await cls.__get_languages__(
                data.language, session
            )
            # 2. get suffix fields
            origin_suffix = languages.origin_lang.suff
            destin_suffix = languages.destin_lang.suff

        # 3. get columns
        origin_field: Union[InstrumentedAttribute, None] = getattr(
            cls.model, f"{field_name}{origin_suffix}"
        )
        destin_field: Union[InstrumentedAttribute, None] = getattr(
            cls.model, f"{field_name}{destin_suffix}"
        )
        if not all((origin_field, destin_field)):
            logger.error(
                f"в таблице '{cls.model.__tablename__}' отсутсвуют поля "
                f"'{field_name}{origin_suffix}' и"
                f"'{field_name}{destin_suffix}'"
            )
            return
        # 4. get filter
        filter: Tuple = (
            origin_field.is_not(None),
            destin_field.is_not(None),
            func.right(destin_field, 1) != cls.watermark,  # только человеческий перевод
        )
        # 5. get total count
        stmt: Select = select(func.count()).select_from(cls.model).where(*filter)
        async with DatabaseManager.session_maker() as session:
            total: int = await session.scalar(stmt)  # кол-во записей
            logger.warning(f"{total=}")
        if total == 0:
            # нет записей для обработки валим
            return
        # 6. получение структуры RequestParamsSchema с пласхолдерами
        async with DatabaseManager.session_maker() as session:
            request_params_schema: RequestParamsSchema = await cls.get_params(
                data, session
            )
        # 7. load ahocoracick
        async with DatabaseManager.session_maker() as session:
            cleaner_auto, translator_auto = await cls.get_ahocorasick(
                languages, session
            )

        # 8. получаем список ids
        async with DatabaseManager.session_maker() as session:
            q: Select = select(cls.model.id).where(*filter)
            response = await session.scalars(q)
            # result = await session.scalars(stmt)
            ids_list: List[int] = response.all()
        # 9. запускаем асинхронный цикл
        for id in ids_list[0:5]:
            async with DatabaseManager.session_maker() as session:
                original, translate = await cls.__get_origin_translate__(
                    id, languages, session, field_name
                )
            if len(original.strip()) == 0 or len(translate.strip()) == 0:
                logger.critical(f"nothing to compaire for {id}")
                continue
            else:
                original = cls.clear_text(original, cleaner_auto)
                translate = cls.clear_text(translate, cleaner_auto)
                data_x = AnalyseBulk(
                    **data.model_dump(mode="json"),
                    original=original,
                    translate=translate,
                )
                # 8. получение подсказок Dict[str, set]
                translation_hints: str = cls.get_hints_translator(
                    original, translator_auto
                )
                user_prompt: str = request_params_schema.messages[1].content
                request_params_schema.messages[1].content = (
                    cls.__analysis_user_prompt_rendering__(
                        user_prompt, translation_hints, languages, data_x
                    )
                )

                response: dict = await cls.run_analyse(
                    request_params_schema, data_x, openai_client
                )
                content = cls.string_to_dict(response)
                """
                lemma: dict = await cls.lemmatization(
                    content,
                    data_x,
                    session,
                    openai_client,
                )
                """
                logger.warning(f"{id}: -----------")
                jprint(content)
                await asyncio.sleep(0)  # передача управления планировщику (Event Loop)

        return
        lang_names: Tuple[str, str] = (
            languages.origin_lang.name,
            languages.destin_lang.name,
        )
        rps_data_dict: dict = rps_data.model_dump(mode="json")
        updated_count: int = 0
        chunk_size: int = 40 or settings.PG_CHUNK
        max_concurrent: int = 10
        query: Select = (
            select(cls.model.id, origin_field, destin_field)
            .where(*filter)
            .order_by(cls.model.id)
            .limit(chunk_size)
        )
        # запуск/получение ahocoresick
        async with DatabaseManager.session_maker() as session:
            aho: Tuple[ahocorasick.Automaton, ahocorasick.Automaton] = (
                await cls.get_ahocorasick(validated_language, session)
            )
        async for weight in cls.__pg_batching__(
            # session,
            openai_client,
            lang_names,
            rps_data_dict,
            origin_field,
            destin_field,
            query=query,
            max_concurrent=max_concurrent,
            filter=filter,
            aho=aho,  # (cleaner_auto, translator_auto)
            total=total,
        ):
            updated_count += weight
        return


class SingleTranslateService(TranslateService):

    @classmethod
    async def single_translate(
        cls, data: TranslateInput, session: AsyncSession, openai_client: AsyncOpenAI
    ):
        """
        запуск простой одиночой задачи на перевод

        """
        # 0. загрузка настроек/параметров (mode="json" - преобразует Enum и другие non Json в str)
        # структура с данными для перевода
        result: RequestParamsSchema = await cls.get_params(data, session)
        # 1. get language
        validated_language: LanguagePairOut = await cls.__get_languages__(
            data.language, session
        )
        # 2. get context
        drink = data.drink
        # 1. load ahocoracick
        cleaner_auto, translator_auto = await cls.get_ahocorasick(
            validated_language, session
        )
        # 2. очистка от мусора
        data.original = cls.clear_text(data.original, cleaner_auto)
        # 3. получение подсказок Dict[str, set]
        # {'dessert fruit': {'фруктовый десерт'},
        #  'black cherry': {'черешня'},
        #  'peaty': {'фенольный', 'торфяной', 'дымный'}}
        translation_hints: str = cls.get_hints_translator(
            data.original, translator_auto
        )
        # 4. заполнение user_prompt
        txt = result.messages[1].content
        result.messages[1].content = cls.__translate_user_prompt_rendering__(
            txt, translation_hints, validated_language, data
        )
        # 5. запуск перевода
        response = await cls.run_translate(result, data, openai_client)
        response["original"] = data.original
        response["params"] = data.params
        return response


class TranslateAnalyzeService(TranslateService):

    @classmethod
    async def analyse_translate2(
        cls,
        ids: List[int],
        data: NewInputSchema,
        session: Union[TrackedAsyncSession, AsyncSession],
        openai_client: AsyncOpenAI,
        field_name: str = "description",
    ) -> bool:
        """
        Анализ переводов: поиск словарных пар → LLM-разбор → лемматизация →
        обновление TranslateHelper.
        Возвращает: {origin: lemmatized_translation}
        """
        # 1. параметры обоих этапов
        request_params_list, cleaner_auto, translator_auto, fields = (
            await cls.__analyse_translate_0__(field_name, data, session)
        )

        tier1: RequestParamsSchemaAdv = request_params_list[0]
        # updated_added records
        nmbr, success, _ = await cls.__analyse_translate_1__(
            tier1,
            openai_client,
            cleaner_auto,
            translator_auto,
            # session,
            fields,
            ids,
        )
        final_resp: bool = await cls.__upd_traslated_with_wtm__(ids, fields, session)
        # return final_resp
        return None

    @classmethod
    async def __analyse_translate_0__(
        cls, field_name: str, data: NewInputSchema, session: TrackedAsyncSession
    ) -> Tuple[
        List,
        ahocorasick.Automaton,
        ahocorasick.Automaton,
        Tuple[InstrumentedAttribute, InstrumentedAttribute],
    ]:
        """stage 0 of analyse_translate
        # 1. параметры обоих этапов
        # 2. Aho-Corasick / загрузка или получение
        # 2.1 получение полей для оценки (оригинал-перевод)
        """
        # 1. параметры обоих этапов
        request_params_list: List[RequestParamsSchemaAdv] = await cls.__get_params__(
            session, data
        )
        tier1: RequestParamsSchemaAdv = request_params_list[0]
        # 2. Aho-Corasick / загрузка или получение
        cleaner_auto, translator_auto = await cls.get_ahocorasick(tier1, session)
        # 2.1 получение полей для оценки (оригинал-перевод)
        fields: Tuple[InstrumentedAttribute, InstrumentedAttribute] = (
            cls.__translate_analys_define_fields_name__(tier1, field_name)
        )
        return request_params_list, cleaner_auto, translator_auto, fields

    @classmethod
    async def __analyse_translate_1__(
        cls,
        tier1: RequestParamsSchemaAdv,
        openai_client: AsyncOpenAI,
        cleaner_auto: ahocorasick.Automaton,
        translator_auto: ahocorasick.Automaton,
        # session: TrackedAsyncSession,
        fields: Tuple[InstrumentedAttribute, InstrumentedAttribute],
        ids: Union[List[int], None],
    ) -> Tuple[int, bool, Union[List[int], None]]:
        """
        # 3. загрузка + нарезка на предложения / Возвращает список (origin, translate, hints) для каждой записи
        # 4. LLM-разбор + слияние без потери ключей
        # 5. лемматизация
        # 6. обновление справочника

        """
        processing: bool = False  # True - найдены слова для обработки, False - нет
        # 3. загрузка + нарезка на предложения / Возвращает список (origin, translate, hints) для каждой записи
        async with DatabaseManager.session_maker() as session:
            logger.warning("__translate_analyse_batch__.start")
            oth_list, ids = await cls.__translate_analyse_batch__(
                ids, tier1, cleaner_auto, translator_auto, session, fields
            )
            logger.warning("__translate_analyse_batch__.end")
        if not oth_list:
            logger.warning("there is no any sentence for analisys")
            return 0, False, None
        # 4. LLM-разбор + слияние без потери ключей
        result: Dict[str, str] = {}  # словарь -> словосочетание: перевод
        translation_hints: Dict[str, Any] = {}
        for origin, translate, hints in oth_list:
            response: dict = await cls.__vllm_analyse__(
                tier1, origin, translate, hints, openai_client
            )
            for key, val in (response or {}).items():
                if not val:
                    continue
                if key in result and result[key] != val:
                    # конфликт: оставляем первый, но фиксируем факт
                    logger.info(
                        f"translate key conflict: {key} -> {result[key]} (kept) / {val} (dropped)"
                    )
                    continue
                result[key] = val
            if hints:
                translation_hints.update(cls._str_to_dict_(hints))
        # 5. лемматизация
        # result2: {original_value: lemma} — как и было, но почищено от None
        if not result:  # словарные слова не найдены:
            logger.warning("there is no any words for the glossary")
            return 0, False, None

        result2: dict = lemmatize_batch(list(result.values())) if result else {}
        if not result2:  # лемматизированные словарные слова не найдены:
            logger.warning("there is no any lemmatized words for the glossary")
            return 0, False, None

        result = {
            key.lower(): result2.get(val)
            for key, val in result.items()
            if result2.get(val)
        }

        # 6. обновление справочника
        langs: Tuple[str, str] = (
            tier1.origin_lang.iso,
            tier1.destin_lang.iso,
        )
        logger.warning("before __update_translate_helper__")
        async with DatabaseManager.session_maker() as session:
            logger.warning("before2 __update_translate_helper__")
            upd_aho: dict = await cls.__update_translate_helper__(
                result, translator_auto, session, langs
            )
            logger.warning("after __update_translate_helper__")
        logger.info(f"translate_helper updated: {upd_aho}")
        return len(upd_aho), True, ids

    @classmethod
    async def __translate_analyse_batch__(
        cls,
        ids: Union[List[int], None],
        tier1: RequestParamsSchemaAdv,
        cleaner_auto,
        translator_auto,
        session: TrackedAsyncSession,
        fields: Tuple[InstrumentedAttribute, InstrumentedAttribute],
        # field_name: str = "description",
    ) -> Tuple[List[Tuple[str, str, str]], List[int]]:
        """
        Загрузка данных из postgresql для анализа перевода (tier1).
        Возвращает список (origin, translate, hints) для каждой пары.
        """
        # fields: Tuple[InstrumentedAttribute, InstrumentedAttribute] = cls.__translate_analys_define_fields_name__(
        # tier1, field_name)
        tmp_list: Tuple[Row[Tuple[int, str, str]]] = (
            await cls.__translate_analys_load_data__(fields, session, ids)
        )
        if ids:
            if len(tmp_list) != len(ids):
                logger.warning(
                    f"translate_analyse_batch: запрошено {len(ids)} id, вернулось {len(tmp_list)} строк"
                )
        else:
            ids = [a for a, b, c in tmp_list]
            logger.warning(
                f"translate_analyse_batch: получено {len(ids)} записей для анализа"
            )
        result: List[Tuple[str, str, str]] = []
        for id, original, translate in tmp_list:
            # 8.0. защита от NULL / пустых
            original = (original or "").strip()
            translate = (translate or "").strip()
            if not original or not translate:
                logger.debug(f"translate_analyse_batch: строка {id} пропущена (пустая)")
                continue

            # 8.1. очистка от мусора
            original = cls.clear_text(original, cleaner_auto)
            translate = cls.clear_text(translate, cleaner_auto)

            # 8.2. точки не совпали — берём весь текст целиком, не рискуем разбиением
            if original.count(".") != translate.count("."):
                hints = cls.get_hints_translator(original, translator_auto)
                result.append((original, translate, hints))
                continue

            # 8.3. точки совпали — режем на группы и сопоставляем по индексу
            original_list = group_sentences(original, 4)
            translate_list = group_sentences(translate, 4)

            # 8.4. СТРАХОВКА: если group_sentences разошёлся — тоже откатываемся
            #      на весь текст целиком. min() НЕ используем — он бы молча
            #      выбросил хвосты с одной стороны.
            if len(original_list) != len(translate_list):
                logger.warning(
                    f"translate_analyse_batch: строка {id} — точки совпали ({original.count(".")}/{translate.count(".")}), "
                    f"но группы разошлись (origin={len(original_list)}, translate={len(translate_list)}). "
                    f"Беру текст целиком."
                )
                hints = cls.get_hints_translator(original, translator_auto)
                result.append((original, translate, hints))
                continue

            for n, origin in enumerate(original_list):
                hints = cls.get_hints_translator(origin, translator_auto)
                result.append((origin, translate_list[n], hints))

        return result, ids

    @classmethod
    async def __update_translate_helper__(
        cls,
        result2: Dict[str, Any],
        translator_auto: ahocorasick.Automaton,
        session: TrackedAsyncSession,
        langs: Tuple[str, str],
    ) -> dict:
        """
        Обновление словаря сложных слов
        0. обновление существующих (добавление варианта перевода
        1. добавление новых пар
        """
        origin, destin = langs
        aho_keys = set(translator_auto.keys())
        new_keys = set(result2.keys())
        intersect = aho_keys & new_keys  # существующие записи
        differ = new_keys - aho_keys  # новые записи
        common_list: list = list(intersect | differ)  # всего записей / пар слов
        logger.warning(
            f"будет обновлено {len(intersect)} записей и добавлено {len(differ)} записей"
        )

        model = TranslateHelper
        # получение существующих записей
        current_helper: List[Type[ModelType]] = await cls.get_translate_helper(
            model, intersect, session, langs
        )
        create_model = TranslateHelperCreate
        # обновление существующих записей
        for m in current_helper:
            val = result2.get(m.word)
            if val not in m.drow:
                logger.warning(f"{m.word=} {m.drow=}")
                m.drow = set((*m.drow, val))
        # создание новых записей
        new_dict: List[dict] = [
            {"word": key, "drow": {val}, "origin": origin, "destin": destin}
            for key, val in result2.items()
            if key in differ
        ]
        try:
            validation = [create_model.model_validate(x) for x in new_dict]
        except Exception as e:
            logger.error(e)
        translate_helper_repository = TranslateHelperRepository
        new_records: dict = await translate_helper_repository.bulk_create(
            new_dict, session
        )
        session.commit()
        # проверка
        # cleaner_auto, translator_auto
        await cls.upd_ahocorasick(langs, session)
        aho_keys = set(translator_auto.keys())
        logger.warning(
            f"добавление новых записей: {'Good' if len(differ - aho_keys) == 0 else 'False'}"
        )
        response = {
            "new records": len(differ),
            "updated_records": len(intersect),
            "result": "success" if len(differ - aho_keys) == 0 else "fault",
        }
        return response

    @classmethod
    async def get_translate_helper(
        cls,
        model: Type[ModelType],
        filter: Set[str],
        session: TrackedAsyncSession,
        langs: Tuple[str, str],
    ) -> Union[List[Type[ModelType]], None]:
        """
        получаем данные из TranslateHelper
        return список моделей
        """
        # 1) тянем только нужные колонки — без оверхеда
        filter_lang = {"origin": langs[0], "destin": langs[1]}
        result = await session.execute(
            select(
                model
                # model.id, model.word, model.drow, model.origin, model.destin
            )
            .where(model.word.in_(filter))
            .filter_by(**filter_lang)
        )

        models_list = result.scalars().all()
        return models_list

    @classmethod
    async def __upd_traslated_with_wtm__(
        cls,
        ids: List[int],
        fields: Tuple[InstrumentedAttribute, InstrumentedAttribute],
        session: AsyncSession,
    ) -> bool:
        """
        обновление проанализированных записей (добавление watermark leamma) в поле translate
        """
        model = cls.model
        zwnj = settings.watermark_lemma
        clear_zwnj = "".join(MARKERS_STR)
        field = fields[1]
        logger.warning(f"{ids=}===========")
        logger.warning(f"{field=}, {fields=}")
        # Конструируем запрос UPDATE: field = field + '\u200c'
        stmt = (
            update(model)
            .where(model.id.in_(ids))
            .values({field: func.rtrim(field, clear_zwnj) + zwnj})
        )
        result = await session.execute(stmt)
        rowcount = result.rowcount
        logger.warning(f"watermarked {rowcount} records from {len(set(ids))}")
        return rowcount > 0  # == len(set(ids))

    # --- BULK ---
    @classmethod
    @background_unique_without_session__
    async def batch_analyse_translate2(
        cls,
        *,
        session: Union[TrackedAsyncSession, AsyncSession],
        openai_client: AsyncOpenAI,
        data: NewInputSchema,
        field_name: str = "description",
        ids: List[int] = None,  # если None - обрабатывает все
        app_state: State = None,
    ) -> bool:
        """ """
        # 1. параметры обоих этапов
        async with DatabaseManager.session_maker() as session:
            request_params_list, cleaner_auto, translator_auto, fields = (
                await cls.__analyse_translate_0__(field_name, data, session)
            )
        tier1: RequestParamsSchemaAdv = request_params_list[0]
        # updated_added records
        nmbr, success, ids = await cls.__analyse_translate_1__(
            tier1,
            openai_client,
            cleaner_auto,
            translator_auto,
            # session,
            fields,
            ids,
        )
        async with DatabaseManager.session_maker() as session:
            logger.warning("before: __upd_traslated_with_wtm__")
            final_resp: bool = await cls.__upd_traslated_with_wtm__(
                ids, fields, session
            )
            logger.warning(f"after: __upd_traslated_with_wtm__ {final_resp}")
        return
