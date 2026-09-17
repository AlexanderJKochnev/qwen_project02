# app.core.services.translate_service.py
"""
service layer for translation service
"""

import time
from typing import AsyncIterator, List, Tuple

import ahocorasick
from fastapi import BackgroundTasks
from loguru import logger  # noqa: F401
from openai import AsyncOpenAI
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import State
from starlette.requests import Request

from app.core.config.database.db_async import DatabaseManager, TrackedAsyncSession
from app.core.config.project_config import settings
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.schemas.translate_schema import (
    AnalysBulkOutSchema,
    AnalyseBulk,
    AnalyseInput,
    LanguagePair,
    LanguagePairOut,
    ListPrompt,
    Prompt,
    PromptOut,
    ProptionSchema,
    RequestParamsSchema,
    SystemMessage,
    TranslateInput,
    UserMessage,
    VLLMAnalysSchema,
    VLLMInputSchema,
)
from app.core.types import ModelType
from app.core.utils.ahocorasick import (
    clean_text_with_aho,
    get_extractor,
    get_translations_with_aho,
)
from app.core.utils.background_tasks import (
    background_unique,
    background_unique_with_async,
    with_async_session,
)
from app.core.utils.common_utils import jprint
from app.support import Drink
from app.support.ollama.repository import (
    ISOLanguageRepository,
    PromptRepository,
    ProptionRepository,
    WriterRuleRepository,
)


class TranslateService:
    """
    новая версия на замену TranslationService
    """

    model: ModelType
    repostory: Repository

    @classmethod
    async def single_translate(
        cls,
        data: TranslateInput,
        session: AsyncSession,
        openai_client: AsyncOpenAI,
        request: Request,
        background_tasks: BackgroundTasks,
    ):
        """
        запуск простой одиночой задачи на перевод

        """
        # 0. загрузка настроек/параметров (mode="json" - преобразует Enum и другие non Json в str)
        data_dict = data.model_dump(mode="json")
        # структура с данными для перевода
        result: VLLMInputSchema = await cls.get_params(data, session)
        logger.critical(f"{result=}")
        # 1. load ahocoracick
        cleaner_auto, translator_auto = await cls.get_ahocorasick(result, session)
        # 2. очистка от мусора
        result.original = cls.clear_text(result.original, cleaner_auto)
        # 3. получение подсказок Dict[str, set]
        # {'dessert fruit': {'фруктовый десерт'},
        #  'black cherry': {'черешня'},
        #  'peaty': {'фенольный', 'торфяной', 'дымный'}}
        translation_hints: str = cls.get_hints_translator(
            result.original, translator_auto
        )
        # 4. обработка первого user_prompt
        cls.__first_user_prompt_rendering__(result, translation_hints)
        # 5. построение messages
        request_params: dict = cls.__get_request_params__(result)
        # 6. запуск перевода
        response = await cls.run_translate(request_params, result, openai_client)

        return response

    @classmethod
    async def run_translate(
        cls, request_params: dict, data: VLLMInputSchema, openai_client: AsyncOpenAI
    ):
        """
        запуск перевода с таймером
        """
        start_ms = time.time() * 1000
        gpu_start = time.time() * 1000
        # Вызываем chat.completions вместо completions
        response = await openai_client.chat.completions.create(**request_params)

        gpu_end_ms = time.time() * 1000
        gpu_duration_sec = (gpu_end_ms - gpu_start) / 1000
        total_duration_sec = (gpu_end_ms - start_ms) / 1000

        completion_tokens = response.usage.completion_tokens

        return {
            "system_prompt": data.prompt[0].system_prompt,
            "user_prompt": data.prompt[0].user_prompt,
            "original": data.original,
            "content": response.choices[0].message.content.strip(),
            "performance": {
                "total_sec": total_duration_sec,
                "gpu_s": gpu_duration_sec,
                "tokens": completion_tokens,
                "speed_tok_per_sec": round(
                    completion_tokens / max(gpu_duration_sec, 0.001), 1
                ),
            },
            "params": data.proption,
        }

    @classmethod
    async def get_params(
        cls, data: TranslateInput, session: AsyncSession
    ) -> VLLMInputSchema:  # Tuple[List[dict], dict, dict]:
        """
        загрузка параметров для настройки
        возвращает VLLMInputSchema
            ДЛЯ ПЕРЕВОДА
        """
        data_dict = data.model_dump(mode="json")
        # 0. оригинальный текст
        original = data.original  # data_dict.get("original")
        # 1. область знаний
        drink = data.drink  # data_dict.get("drink")
        # 2. список уникальных system_prompts и user_prompts
        system_prompt: SystemMessage = data.system_prompt
        await cls.__get_system_prompt__(system_prompt, session)
        logger.critical(f"{system_prompt=}")
        user_prompt: UserMessage = data.user_prompt
        await cls.__get_user_prompt__(user_prompt, session)
        logger.critical(f"{user_prompt}")
        jprint(data.model_dump(mode="json"))

        # prompts = await cls.__get_prompts__(data.prompts, session)
        # 3. params: str
        proption = await cls.__get_proptions__(data_dict, session)
        # 4. lang: str
        validated_language = await cls.__get_languages__(data_dict, session)
        result = VLLMInputSchema(
            original=original,
            prompt=prompts,
            language=validated_language,
            proption=proption,
            drink=drink,
        )
        return result

    @classmethod
    async def get_message(cls):
        """
        получает данные и возвращает messages
        """
        pass

    @classmethod
    async def __get_system_prompt__(cls, data: SystemMessage, session: AsyncSession):
        """get system prompt by name"""
        role: str = data.content
        repository = PromptRepository
        result = await repository.get_role(role, session)
        data.content = result

    @classmethod
    async def __get_user_prompt__(cls, data: UserMessage, session: AsyncSession):
        """get user prompt by name"""
        role: str = data.content
        repository = WriterRuleRepository
        result = await repository.get_user_prompt(role, session)
        data.content = result

    @classmethod
    async def __get_prompts__(
        cls, data: ListPrompt, session: AsyncSession
    ) -> List[PromptOut]:
        """
        получение промптов
        """
        # original = data_dict.get("original")
        prompts = data.prompts  # data_dict.get("prompts")

        sys_prompts = set()
        use_prompts = set()
        for item in prompts:
            sys_prompts.add(item.get("system_prompt"))
            use_prompts.add(item.get("user_prompt"))
        sys_prompt_repository = PromptRepository
        user_prompt_repository = WriterRuleRepository
        system_dict: dict = await sys_prompt_repository.get_roles(sys_prompts, session)
        # row.role: (row.id, row.system_prompt, row.role)
        user_dict: dict = await user_prompt_repository.get_user_prompts(
            use_prompts, session
        )
        # row.name: (row.prompt,)

        return [
            PromptOut(
                system_prompt=system_dict.get(item.get("system_prompt"))[0],
                user_prompt=user_dict.get(item.get("user_prompt"))[0],
            )
            for item in prompts
        ]

    @classmethod
    async def __get_proptions__(
        cls, data_dict: dict, session: AsyncSession
    ) -> ProptionSchema:
        """
        получение proption
        """
        params = data_dict.get("params")
        params_repository = ProptionRepository
        proption_dict: dict = await params_repository.get_proption(params, session)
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
    async def __get_origin_translate__(
        cls, id: int, languages: LanguagePairOut, session: AsyncSession
    ) -> Tuple[str, str]:
        """
        получение оригинала и перевода для оценки
        """
        model = Drink
        fields_name: List[str] = [
            f"description{suffix}"
            for suffix in (languages.origin_lang.suff, languages.destin_lang.suff)
        ]
        fields: List = [getattr(Drink, field_name) for field_name in fields_name]

        query = select(*fields).where(model.id == id)
        resp = await session.execute(query)
        # {description: description_ru}
        # result: dict = dict(resp.all())
        result = resp.all()[0]
        return result

    @classmethod
    async def get_ahocorasick(
        cls, data: VLLMInputSchema, session: AsyncSession
    ) -> Tuple[ahocorasick.Automaton, ahocorasick.Automaton]:
        """
        загрузка словарей aho corasick в память (await get_extractor...
        при первойм использовании - грузит из базы данных - медленно
        при последующих - берет из памяти - крайне быстро
        (словари идентифицируются по названию и зависят от пары языков и типа словаря:
         "cleaner": находит и удаляет мусорные знаки из текста
         "translator_en_ru": помошник переводчика с английского на русский
        """
        lang_origin = data.language.origin_lang.iso
        lang_destin = data.language.destin_lang.iso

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
        translation_hints = get_translations_with_aho(phrase, translator_auto)
        hints_str = cls.__hints_prepaire__(translation_hints)
        return hints_str

    @classmethod
    def __hints_prepaire__(cls, hints: dict) -> str:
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

    @classmethod
    def __first_user_prompt_rendering__(cls, data: VLLMInputSchema, translation_hints):
        """
        подготовка первого user_prompt - замена placeholders на актуальные значения
         1. "{phrase}": текст оригинала
         2. {lang} : язык перевода
         3. {translation_hints}
        """
        user_prompt: str = data.prompt[0].user_prompt
        data.prompt[0].user_prompt = user_prompt.format(
            phrase=data.original,
            lang=data.language.destin_lang.name,
            translation_hints=translation_hints,
            drink=data.drink,
        )

    @classmethod
    def __analysis_user_prompt_rendering__(cls, data: VLLMAnalysSchema):
        """
        замена placeholders на актуальные значения
         1. "{phrase}": текст оригинала
         2. {lang_origin} : язык оригинала
         3. {translation_hints}
         4. {translate}: текст перевода
         5. {lang_dest}: язык перевода
        """
        user_prompt: str = data.prompt[0].user_prompt
        data.prompt[0].user_prompt = user_prompt.format(
            phrase=data.original,
            translate=data.translate,
            lang_origin=data.language.origin_lang.name,
            translation_hints=data.translation_hints,
            lang_dest=data.language.destin_lang.name,
        )

    @classmethod
    def __build_message__(
        cls, system_prompt: str, user_prompt: str, proption: ProptionSchema
    ) -> dict:
        """
        построение структуры для передачи в vLLM
        своя для кажой пары system/user prompts
        меняет на месте
        """
        if isinstance(proption, ProptionSchema):  # на всякий случай проверяем
            proption_dict = proption.model_dump(mode="json")
        proption_dict["messages"] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        proption_dict["model"] = "/model"  # "gemma-3-4b-it"
        return proption_dict

    @classmethod
    def __get_request_params__(cls, data: VLLMInputSchema) -> dict:
        """
        построение messages
        """
        system_prompt = data.prompt[0].system_prompt
        user_prompt = data.prompt[0].user_prompt
        # параметры для vllm
        request_params: dict = cls.__build_message__(
            system_prompt, user_prompt, data.proption
        )
        return request_params

    @classmethod
    async def translate(cls, request_params: dict, openai_client: AsyncOpenAI):
        """
        перевод
        """
        # Вызываем chat.completions вместо completions
        response = await openai_client.chat.completions.create(**request_params)
        return response

    @classmethod
    async def run_analyse(
        cls, request_params: dict, data: VLLMAnalysSchema, openai_client: AsyncOpenAI
    ):
        """
        запуск оценки перевода с таймером
        """
        start_ms = time.time() * 1000
        gpu_start = time.time() * 1000
        # Вызываем chat.completions вместо completions
        response = await openai_client.chat.completions.create(**request_params)

        gpu_end_ms = time.time() * 1000
        gpu_duration_sec = (gpu_end_ms - gpu_start) / 1000
        total_duration_sec = (gpu_end_ms - start_ms) / 1000

        completion_tokens = response.usage.completion_tokens

        return {
            "system_prompt": data.prompt[0].system_prompt,
            "user_prompt": data.prompt[0].user_prompt,
            "original": data.original,
            "tranlsate": data.translate,
            "content": response.choices[0].message.content.strip(),
            "performance": {
                "total_sec": total_duration_sec,
                "gpu_s": gpu_duration_sec,
                "tokens": completion_tokens,
                "speed_tok_per_sec": round(
                    completion_tokens / max(gpu_duration_sec, 0.001), 1
                ),
            },
            "params": data.proption,
        }

    @classmethod
    def string_to_dict(cls, data: dict):
        """
        парсит значение content в словарь
        """
        result = {}
        text = data.get("content")
        for line in text.strip().split("\n"):
            # Отрезаем ведущий дефис и пробелы, затем делим по первому двоеточию
            key, value = line.lstrip("- ").split(":", 1)
            result[key.strip()] = value.strip()
        data["content"] = result

    @classmethod
    async def iter_source_rows(
        cls,
        languages: LanguagePairOut,
        session: AsyncSession,
        fields_core: list[str],
        batch_size: int = settings.PG_CHUNK,
    ) -> AsyncIterator[list[dict]]:
        """
        Отдаёт чанки словарей: [{'id': ..., 'field1_en': ..., 'field1_ru': ..., ...}, ...]
        """
        last_id = 0
        src = languages.origin_lang.suff
        dst = languages.destin_lang.suff

        # какие пары колонок реально нужны
        col_pairs = []
        for field in fields_core:
            c_src = getattr(cls.model, f"{field}{src}")
            c_dst = getattr(cls.model, f"{field}{dst}")
            col_pairs.append((field, c_src, c_dst))

        while True:
            cols = [cls.model.id]
            for _, c_src, c_dst in col_pairs:
                cols.extend([c_src, c_dst])

            conditions = [cls.model.id > last_id]
            for _, c_src, c_dst in col_pairs:
                conditions.append(c_src.is_not(None))
                conditions.append(c_dst.is_not(None))

            stmt = (
                select(*cols)
                .where(and_(*conditions))
                .order_by(cls.model.id)
                .limit(batch_size)
            )
            rows = (await session.execute(stmt)).all()
            if not rows:
                break

            chunk = []
            for row in rows:
                rec = {"id": row[0]}
                idx = 1
                for field, _, _ in col_pairs:
                    rec[f"{field}{src}"] = row[idx]
                    idx += 1
                    rec[f"{field}{dst}"] = row[idx]
                    idx += 1
                chunk.append(rec)

            last_id = rows[-1][0]
            yield chunk

    @staticmethod
    def get_analyse_bulk(language: LanguagePair):
        system_prompt = settings.TRANSLATE_ANALYSER_SYSTEM_PROMPT
        user_prompt = settings.TRANSLATE_ANALYSER_USER_PROMPT
        params = "cold"  # перенести потом в .env
        prompt = Prompt(system_prompt=system_prompt, user_prompt=user_prompt)
        return AnalyseBulk(
            prompts=[prompt],
            language=language,
            params=params,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )

    # -------------------------------------------------
    @classmethod
    async def get_request_params_schema(
        cls, data: AnalyseBulk, session: TrackedAsyncSession
    ) -> RequestParamsSchema:
        """
        получение структуры RequestParamsSchema
        """
        # 0. получение пары языков
        languages: LanguagePairOut = await cls.__get_languages__(data.language, session)
        # 1. список уникальных system_prompts и user_prompts
        # prompts = await cls.__get_prompts__(data_dict, session)
        # 2. params: str
        # proption = await cls.__get_proptions__(data_dict, session)

    @classmethod
    async def analyse_translate(
        cls,
        id: int,
        data: AnalyseBulk,
        session: AsyncSession,
        openai_client: AsyncOpenAI,
    ):
        """
        ЭТО ПРОСТО ТЕСТИРОВАНИЕ !!!
        запуск простой одиночой задачи на анализ качественного перевода
        на выходе список трудных слов
        0. получение пары языков
        1. определение полей для загрузки
        2. загрузка переводов
        3. формирование user prompt
        4. формирование настроек
        5. запрос
        """
        id = data.id
        data_dict = data.model_dump(mode="json")

        # 0. получение пары языков
        languages: LanguagePairOut = await cls.__get_languages__(data_dict, session)
        # 1. список уникальных system_prompts и user_prompts
        prompts = await cls.__get_prompts__(data_dict, session)
        # 2. params: str
        proption = await cls.__get_proptions__(data_dict, session)

        # 3. определение полей для загрузки (по умолчанию 'description'
        origin, translate = await cls.__get_origin_translate__(id, languages, session)

        # 4. сборка
        result = VLLMAnalysSchema(
            original=origin,
            translate=translate,
            prompt=prompts,
            language=languages,
            proption=proption,
        )
        # 5. load ahocoracick
        cleaner_auto, translator_auto = await cls.get_ahocorasick(result, session)
        # 6. очистка от мусора
        result.original = cls.clear_text(result.original, cleaner_auto)
        result.translate = cls.clear_text(result.translate, cleaner_auto)
        # 7. получение подсказок Dict[str, set]
        translation_hints: str = cls.get_hints_translator(
            result.original, translator_auto
        )
        result.translation_hints = translation_hints
        # 8. обработка user_prompt (замена palceholders на фактические значения
        cls.__analysis_user_prompt_rendering__(result)
        # 5. построение messages
        request_params: dict = cls.__get_request_params__(result)
        # 6. запуск анализа
        response: dict = await cls.run_analyse(request_params, result, openai_client)
        cls.string_to_dict(response)
        return response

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
        анализирует одобренные переводы и добавляет подсказки в словарь
        0. определяем промпты, proption, language
        1. создаем структуру 'messages'
        2. определяем пары полей для перевода
        в цикле
        3. получаем данные для перевода
        4. передаем через семафор в vllm
        5. получаем пары терминов
        6. bulk update_or_create to TranslateHelper
        """
        data: AnalyseBulk = cls.get_analyse_bulk(language)
        data_dict: data.model_dump(mode="json")
        langs = cls.__get_languages__()

        logger.critical(f"test run_translate_analysis. {data=}")

        # return {"result": True}
