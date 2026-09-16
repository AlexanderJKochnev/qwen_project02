# app.core.services.translate_service.py
"""
service layer for translation service
"""

import asyncio
import json
import time


import ahocorasick
from typing import AsyncIterator, Dict, Any, List, Tuple

import httpx
from fastapi import BackgroundTasks
from openai import AsyncOpenAI
from loguru import logger  # noqa: F401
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
    LanguagePairOut,
    PromptOut,
    ProptionSchema,
    TranslateInput,
    VLLMAnalysSchema,
    VLLMInputSchema,
)
from app.core.types import ModelType
from app.core.utils.ahocorasick import (
    clean_text_with_aho,
    get_extractor,
    get_translations_with_aho,
)
from app.core.utils.background_tasks import background_unique, with_async_session
from app.core.utils.common_utils import jprint, replaceX
from app.support import Drink
from app.support.ollama.repository import (
    ISOLanguageRepository,
    PromptRepository,
    ProptionRepository,
    WriterRuleRepository,
)
from app.support.vllm.dataclasses import DrinkTranslateData, HandbookTranslateData

from abc import ABC, abstractmethod
from typing import Optional


class BaseService(ABC):
    """Базовый класс для всех сервисов"""

    def __init__(self):
        self._closed = False
        self.http_client: Optional[httpx.AsyncClient] = None

    @abstractmethod
    async def initialize(self):
        """Инициализация сервиса (создание клиентов и т.д.)"""
        pass

    @abstractmethod
    async def close(self):
        """Закрытие ресурсов"""
        pass

    @abstractmethod
    async def health_check(self) -> bool:
        """Проверка работоспособности сервиса"""
        pass

    def is_closed(self) -> bool:
        return self._closed


class TranslationService(BaseService):
    def __init__(self, config: dict = None):
        super().__init__()
        self.config = config or {}
        self.client = None
        self.model_name = self.config.get("model", "/model")
        self.lang_map = {
            "ru": "Russian",
            "en": "English",
            "de": "German",
            "fr": "French",
            "es": "Spanish",
            "it": "Italian",
            "zh": "Chinese",
            "ja": "Japanese",
        }

    async def initialize(self):
        """Инициализация сервиса"""
        if self.http_client is None:
            self.http_client = httpx.AsyncClient(
                limits=httpx.Limits(
                    max_keepalive_connections=5,
                    max_connections=10,
                    keepalive_expiry=30.0,
                ),
                timeout=httpx.Timeout(60.0, connect=10.0),
                # http2=True
            )
            await self.http_client.__aenter__()

        self.client = AsyncOpenAI(
            base_url=self.config.get("base_url", "http://vllm-node:8000/v1/"),
            api_key="token-not-needed",
            http_client=self.http_client,
            max_retries=0,
        )
        return self

    async def close(self):
        """Закрытие ресурсов"""
        if not self._closed and self.http_client:
            await self.http_client.aclose()
            self._closed = True

    async def health_check(self) -> bool:
        """Проверка работоспособности"""
        try:
            # Простой пинг
            return self.client is not None
        except Exception:
            return False

    def _build_messages(
        self,
        system_prompt: str,
        user_prompt: str,
        lang_code: str,
        phrase: str,
        drink: str = None,
        hints: dict = None,
    ) -> list:
        """
        Формирует структурированный массив сообщений для Chat Completions API.
        vLLM автоматически применит к нему ChatML шаблоны для Qwen.
        """
        hints_str = ""
        if hints:
            lines = []
            for word, translation_set in hints.items():
                # Превращаем {'вариант1', 'вариант2'} в строку "вариант1" или "вариант2"
                variants = ", ".join(f"'{t}'" for t in sorted(translation_set))
                # Формируем строчку по стилю вашего промпта
                lines.append(
                    f"\n- Слово или фразу '{word.lower()}' переводи как {variants.lower()}."
                )

            # Склеиваем все найденные подсказки
            hints_str = "".join(lines)

        target_lang = lang_code
        system_prompt = system_prompt.format(lang=target_lang)
        user_prompt = user_prompt.format(
            lang=target_lang, phrase=phrase, drink=drink, translation_hints=hints_str
        )
        # ВНИМАНИЕ КОСТЫЛЬ - В КОНЦЕ user_prompt ДОПИСЫВАЕМ ВОЛШЕБНОЕ ЗАКЛИНАНИЕ (если оно есть)
        # if not user_prompt.endswith(self.hang):
        #     user_prompt = f'{user_prompt}. {self.hang}'
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    def _prepare_params(self, **kwargs) -> Dict[str, Any]:
        """Подготавливает параметры для vLLM (Chat Completions)"""
        # Для точного перевода терминов виноделия рекомендую держать температуру 0.1-0.2
        params = {
            "model": self.model_name,
            "temperature": kwargs.get("temperature", 0.1),
            "top_p": kwargs.get("top_p", 0.85),
            "max_tokens": kwargs.get("max_tokens", 2048),
            "frequency_penalty": kwargs.get("frequency_penalty", 0.2),
            "presence_penalty": kwargs.get("presence_penalty", 0.1),
            "seed": kwargs.get("seed", 42),
        }

        # extra_body для продвинутых параметров vLLM
        extra_body = {}

        if (top_k := kwargs.get("top_k", 50)) > 0:
            extra_body["top_k"] = top_k

        # Qwen хорошо реагирует на repetition_penalty (в OpenAI SDK это часто передается в extra_body)
        if (
            repetition_penalty := kwargs.get(
                "repetition_penalty", kwargs.get("repeat_penalty", 1.1)
            )
        ) != 1.1:
            extra_body["repetition_penalty"] = repetition_penalty

        if (min_p := kwargs.get("min_p", 0.04)) != 0.04:
            extra_body["min_p"] = min_p

        if (typical_p := kwargs.get("typical_p", 0.92)) != 0.92:
            extra_body["typical_p"] = typical_p

        if kwargs.get("stop"):
            params["stop"] = kwargs["stop"]

        if extra_body:
            params["extra_body"] = extra_body

        return params

    async def translate(
        self,
        phrase: str,
        system_prompt: str,
        user_prompt: str,
        lang: str,
        drink: str,
        **params,
    ) -> Dict[str, Any]:
        """Основной метод перевода, адаптированный под Qwen (Chat API)"""
        start_ms = time.time() * 1000
        # упрощаем phrase
        # phrase = pre_process_wine_text(phrase)
        # Вместо текстовой строки генерируем массив ролей (System / User)
        messages = self._build_messages(system_prompt, user_prompt, lang, phrase, drink)
        request_params = self._prepare_params(**params)
        request_params["messages"] = messages
        logger.warning(f"{messages=}")
        gpu_start = time.time() * 1000

        # Вызываем chat.completions вместо completions
        response = await self.client.chat.completions.create(**request_params)

        gpu_end_ms = time.time() * 1000
        gpu_duration_sec = (gpu_end_ms - gpu_start) / 1000
        total_duration_sec = (gpu_end_ms - start_ms) / 1000

        completion_tokens = response.usage.completion_tokens

        return {
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "original": phrase,  # Изменился парсинг ответа: теперь текст лежит в .message.content
            "content": response.choices[0].message.content.strip(),
            "performance": {
                "total_sec": total_duration_sec,
                "gpu_s": gpu_duration_sec,
                "tokens": completion_tokens,
                "speed_tok_per_sec": round(
                    completion_tokens / max(gpu_duration_sec, 0.001), 1
                ),
            },
            "params": params,
        }

    async def _translate_single_task(
        self,
        semaphore: asyncio.Semaphore,
        p_id: int,
        phrase: str,
        s_id: int,
        s_prompt: str,
        u_id: int,
        u_prompt: str,
        lang: str,
        drink: str,
        single_params: dict,
        translation_hint: dict,
    ) -> Dict[str, Any]:
        """Обработка одной конкретной комбинации параметров и текстов"""
        messages = self._build_messages(
            s_prompt, u_prompt, lang, phrase, drink, translation_hint
        )
        logger.warning(messages)
        request_params = self._prepare_params(**single_params)
        request_params["messages"] = messages
        try:
            async with semaphore:
                # start_time = time.time()
                response = await self.client.chat.completions.create(**request_params)
                # duration_s = time.time() - start_time
                content = response.choices[0].message.content.strip()
                # В КОНЦЕ user_prompt УБИРАЕМ ВОЛШЕБНОЕ ЗАКЛИНАНИЕ (если оно есть)
                if content.startswith(self.hang):
                    content = replaceX(content, self.hang)
                    # content = content.replace(self.hang, '', 1)
        except Exception as e:
            # Фиксируем ошибку, чтобы не ломать весь batch insert в БД
            content = f"ERROR: {str(e)}"
        return {
            "drink_id": p_id,
            "drink": f"{drink}",
            "lang_result": lang,
            "prompt_id": s_id,
            "writerrule_id": u_id,
            "proption_id": single_params.get("id"),
            "origin": phrase,
            "result": content,
            "hint": translation_hint,
            # 'duration': round(duration_s, 4)
        }

    async def translate_batch(
        self,
        phrases: List[Tuple[int, str]],
        system_prompts: List[Tuple[int, str]],
        user_prompts: List[Tuple[int, str]],
        params: List[dict],
        lang: str,
        drink: str,
        max_concurrent_requests: int = 128,
    ) -> List[Dict[str, Any]]:
        """
        Метод группового перевода всех комбинаций (Декартово произведение).
        Порядок обхода: system_prompt -> param -> phrase -> user_prompt
        translation_hints не используется !!!
        """
        semaphore = asyncio.Semaphore(max_concurrent_requests)
        results = []
        total_tasks = (
            len(system_prompts) * len(params) * len(phrases) * len(user_prompts)
        )
        remain_tasks = total_tasks
        logger.info(f"Запуск перевода. Всего комбинаций: {total_tasks}")
        start_time = time.time()
        for s_id, s_prompt, _ in system_prompts:
            for single_params in params:
                # Для конкретного системного промпта и параметров собираем пачку задач
                group_tasks = []
                # Внутренние циклы выполняются конкурентно (у них общие s_prompt и params)
                for c, (p_id, phrase) in enumerate(phrases):
                    for u_id, u_prompt, _ in user_prompts:
                        task = self._translate_single_task(
                            semaphore,
                            p_id,
                            phrase,
                            s_id,
                            s_prompt,
                            u_id,
                            u_prompt,
                            lang,
                            drink,
                            single_params,
                        )
                        group_tasks.append(task)
                        remain_tasks -= 1
                # Ждем выполнение текущей группы. vLLM считает s_prompt ОДИН раз для всей группы
                group_results = await asyncio.gather(*group_tasks)
                duration_s = time.time() - start_time
                logger.info(
                    f"обработано {total_tasks - remain_tasks} записей из {total_tasks} за {duration_s} сек"
                )
                results.extend(group_results)
        logger.success(f"Перевод завершен. Успешно обработано {total_tasks} записей.")
        return results

    async def _evaluate_single_task_(
        self,
        semaphore: asyncio.Semaphore,
        row: dict,  # Принимает ваш словарь из памяти
        xcounter: list,
        total_tasks: int,
        system_prompt: str,
        user_prompt: str,
    ) -> dict:
        """Оценка одного перевода моделью-критиком по вашей структуре полей"""
        target_lang = self.lang_map.get(row["lang_result"][:2], row["lang_result"])
        system_content = system_prompt.format(lang=target_lang)
        user_content = self.render_expert_user_prompt(
            user_prompt, row["drink"], row["origin"], row["result"], row["hint"]
        )
        # Для экспертной оценки всегда используем температуру 0.0
        request_params = self._prepare_params(temperature=0.0)
        request_params["messages"] = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content},
        ]
        logger.warning("request_params")
        jprint(f"{request_params}")

        try:
            async with semaphore:
                start_time = time.time()
                response = await self.client.chat.completions.create(**request_params)
                duration_s = time.time() - start_time

            # raw_content = response.choices.message.content.strip()
            raw_content = response.choices[0].message.content.strip()
            clean_json = raw_content.replace("```json", "").replace("```", "").strip()
            parsed_eval = json.loads(clean_json)
            logger.critical(1)
            jprint(parsed_eval)
            t_score = parsed_eval.get("translation_score", 0)
            text_score = parsed_eval.get("text_score", 0)
            reasoning = parsed_eval.get("reasoning", "")
            errors = parsed_eval.get("errors", "")

        except Exception as e:
            duration_s = 0
            t_score, text_score = 0, 0
            reasoning = f"ERROR: {str(e)}"
            logger.error(f"Ошибка при оценке drink_id={row['drink_id']}: {e}")
        finally:
            xcounter[0] += 1
            if xcounter[0] % 10 == 0:
                logger.info(f"Оценено {xcounter[0]} из {total_tasks} переводов")

        # Обогащаем исходный словарь оценками (удобно для сохранения всей строки в Postgres)
        evaluated_row = row.copy()
        evaluated_row.update(
            {
                "translation_score": t_score,
                "text_score": text_score,
                "total_score": round((t_score + text_score) / 2, 2),  # Средний балл
                "expert_reasoning": reasoning,
                "eval_duration": round(duration_s, 4),
                "errors": errors,
            }
        )
        return evaluated_row

    async def evaluate_translations_batch(
        self,
        translated_records: list[dict],
        d: DrinkTranslateData | HandbookTranslateData,
        max_concurrent_requests: int = 128,
    ) -> list[dict]:
        """Массовая оценка пула выполненных переводов"""
        semaphore = asyncio.Semaphore(max_concurrent_requests)
        total_tasks = len(translated_records)

        logger.info(
            f"Запуск процесса экспертизы. Всего записей на оценку: {total_tasks}"
        )

        xcounter = [0]
        tasks = []
        system_prompt = d.expert_system_prompt[1]
        user_prompt = d.expert_user_prompt[1]
        for row in translated_records:
            task = self._evaluate_single_task_(
                semaphore, row, xcounter, total_tasks, system_prompt, user_prompt
            )
            tasks.append(task)

        return await asyncio.gather(*tasks)

    def rank_translation_configs(self, evaluated_records: list[dict]) -> list[dict]:
        """
        Ранжирование комбинаций настроек по среднему баллу всех фраз.
        Помогает выбрать лучший конфиг для заданной subcat.
        """
        configs = {}

        for row in evaluated_records:
            # Уникальный ключ комбинации настроек
            key = (row["prompt_id"], row["writerrule_id"], row["proption_id"])

            if key not in configs:
                configs[key] = {
                    "scores": [],
                    "prompt_id": row["prompt_id"],
                    "writerrule_id": row["writerrule_id"],
                    "proption_id": row["proption_id"],
                }

            configs[key]["scores"].append(row["total_score"])

        ranking = []
        for key, data in configs.items():
            avg_score = (
                sum(data["scores"]) / len(data["scores"]) if data["scores"] else 0
            )
            ranking.append(
                {
                    "prompt_id": data["prompt_id"],
                    "writerrule_id": data["writerrule_id"],
                    "proption_id": data["proption_id"],
                    "avg_total_score": round(avg_score, 2),
                    "total_phrases_evaluated": len(data["scores"]),
                }
            )

        # Сортируем: сверху самые высокие средние баллы
        ranking.sort(key=lambda x: x["avg_total_score"], reverse=True)
        return ranking

    def get_best_translations_for_phrase(
        self, evaluated_records: list[dict], drink_id: int
    ) -> list[dict]:
        """
        Возвращает отранжированный список всех вариантов перевода для конкретной фразы (drink_id).
        Первый элемент списка [0] — самый идеальный кандидат для вставки в основную БД.
        """
        # Фильтруем только варианты для нужной фразы
        phrase_variants = [
            row for row in evaluated_records if row["drink_id"] == drink_id
        ]

        # Сортируем по качеству (сначала лучшие)
        phrase_variants.sort(key=lambda x: x["total_score"], reverse=True)
        return phrase_variants

    def rank_translation_configs_v2(self, evaluated_records: list[dict]) -> list[dict]:
        """Ранжирование конфигураций с расчетом среднего, лучшего и худшего баллов"""
        configs = {}
        for row in evaluated_records:
            key = (row["prompt_id"], row["writerrule_id"], row["proption_id"])
            if key not in configs:
                configs[key] = {
                    "scores": [],
                    "prompt_id": row["prompt_id"],
                    "writerrule_id": row["writerrule_id"],
                    "proption_id": row["proption_id"],
                }
            configs[key]["scores"].append(row["total_score"])

        ranking = []
        for key, data in configs.items():
            scores = data["scores"]
            ranking.append(
                {
                    "prompt_id": data["prompt_id"],
                    "writerrule_id": data["writerrule_id"],
                    "proption_id": data["proption_id"],
                    "avg_score": round(sum(scores) / len(scores), 2) if scores else 0.0,
                    "min_score": min(scores) if scores else 0.0,
                    "max_score": max(scores) if scores else 0.0,
                    "total_phrases": len(scores),
                }
            )

        ranking.sort(key=lambda x: x["avg_score"], reverse=True)
        return ranking

    async def real_batch(
        self,
        phrases: List[Tuple[int, str]],
        d: HandbookTranslateData | DrinkTranslateData,
        # system_prompt: Tuple[int, str],
        # user_prompt: Tuple[int, str], param: dict, lang: str, drink: str,
        max_concurrent_requests: int = 128,
    ) -> List[Dict[str, Any]]:
        """
        Метод группового перевода текстов.
        Порядок обхода: system_prompt -> param -> phrase -> user_prompt
        """
        semaphore = asyncio.Semaphore(max_concurrent_requests)
        results = []
        total_tasks = len(phrases)
        remain_tasks = total_tasks
        logger.info(f"Запуск перевода. Всего комбинаций: {total_tasks}")
        start_time = time.time()
        group_tasks = []
        for c, (p_id, phrase, translation_hint, descr1) in enumerate(phrases):
            # descr1 = subcategory_id for drink or d.descr for handbook
            u_id, u_prompt, _ = d.user_prompt
            s_id, s_prompt, _ = d.system_prompt
            single_params = d.params
            if isinstance(d.descr, str):
                descr = d.descr
            elif isinstance(d.descr, dict):
                descr = d.descr.get(descr1)
            task = self._translate_single_task(
                semaphore,
                p_id,
                phrase,
                s_id,
                s_prompt,
                u_id,
                u_prompt,
                d.language_destination,
                descr,
                single_params,
                translation_hint,
            )
            group_tasks.append(task)
            remain_tasks -= 1
        # Ждем выполнение текущей группы. vLLM считает s_prompt ОДИН раз для всей группы
        group_results = await asyncio.gather(*group_tasks)
        duration_s = time.time() - start_time
        logger.info(
            f"обработано {total_tasks - remain_tasks} записей из {total_tasks} за {duration_s} сек"
        )
        results.extend(group_results)
        logger.success(f"Перевод завершен. Успешно обработано {total_tasks} записей.")
        return results

    def render_expert_user_prompt(
        self, template: str, subject_info: str, origin: str, result: str, hints: dict
    ) -> str:
        """
        Форматирует USER_PROMPT для эксперта, внедряя подсказки из второго бора в качестве глоссария.
        """
        hints_str = ""

        if hints:
            lines = ["\n"]
            for word, translation_set in hints.items():
                variants = ", ".join(f"'{t}'" for t in sorted(translation_set))
                # lines.append(f"- '{word}': can be translated as {variants}")
                lines.append(f"- '{word}': {variants}")
            hints_str = "\n".join(lines)

        return template.format(
            subject_info=subject_info,
            origin=origin,
            result=result,
            translation_hints=hints_str,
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
        result: VLLMInputSchema = await cls.get_params(data_dict, session)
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
        cls, data_dict: dict, session: AsyncSession
    ) -> VLLMInputSchema:  # Tuple[List[dict], dict, dict]:
        """
        загрузка параметров для настройки
        возвращает VLLMInputSchema
            ДЛЯ ПЕРЕВОДА
        """
        # 0. оригинальный текст
        original = data_dict.get("original")
        # 1. область знаний
        drink = data_dict.get("drink")
        # 2. список уникальных system_prompts и user_prompts
        prompts = await cls.__get_prompts__(data_dict, session)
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
    async def __get_prompts__(
        cls, data_dict: dict, session: AsyncSession
    ) -> List[PromptOut]:
        """
        получение промптов
        """
        original = data_dict.get("original")
        prompts = data_dict.get("prompts")

        sys_prompts = set()
        use_prompts = set()
        for item in prompts:
            sys_prompts.add(item.get("system_prompt"))
            use_prompts.add(item.get("user_prompt"))
        sys_prompt_repository = PromptRepository
        user_prompt_repository = WriterRuleRepository
        system_dict: dict = await sys_prompt_repository.get_roles(sys_prompts, session)
        # row.role: (row.id, row.system_prompt, row.role)
        user_dict: dict = await user_prompt_repository.get_user_prompt(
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
        cls, data_dict: dict, session: AsyncSession
    ) -> LanguagePairOut:
        """
        получение языков
        """
        language: dict = data_dict.get("language")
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
    async def analyse_translate(
        cls,
        data: AnalyseInput,
        session: AsyncSession,
        openai_client: AsyncOpenAI,
        request: Request,
        background_tasks: BackgroundTasks,
    ):
        """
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
        # 1. определение полей для загрузки (по умолчанию 'description'
        origin, translate = await cls.__get_origin_translate__(id, languages, session)
        # 2. список уникальных system_prompts и user_prompts
        prompts = await cls.__get_prompts__(data_dict, session)
        # 3. params: str
        proption = await cls.__get_proptions__(data_dict, session)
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
    async def bulk_analyse_translate(
        cls,
        data: AnalyseBulk,
        session: TrackedAsyncSession,
        openai_client: AsyncOpenAI,
        request: Request,
        background_tasks: BackgroundTasks,
    ):
        """
        # 1. получение пары языков
        # 2. список уникальных system_prompts и user_prompts
        # 3. получаем proption
        # 4. сборка структуры
        # 5. запуск background_tasks
        """
        data_dict = data.model_dump(mode="json")
        app_state = session._app_state
        # 0. получение пары языков
        languages: LanguagePairOut = await cls.__get_languages__(data_dict, session)
        # 2. список уникальных system_prompts и user_prompts
        prompts = await cls.__get_prompts__(data_dict, session)
        # 3. params: str
        proption = await cls.__get_proptions__(data_dict, session)
        # 4. сборка структуры
        pre_prompt = AnalysBulkOutSchema(
            prompt=prompts, language=languages, proption=proption
        )
        # 5. запуск background_tasks
        result = await cls.run_background_analysys_tasks(
            session_factory=DatabaseManager.session_maker,
            app_state=app_state,
            pre_prompt=pre_prompt,
            openai_client=openai_client,
        )
        return True

    @classmethod
    @background_unique
    @with_async_session
    async def run_background_analysys_tasks(
        cls,
        *,  # <--- ВСЕ аргументы ниже можно передать ТОЛЬКО по имени (как kwargs)
        session,  # Сюда декоратор запишет готовую сессию
        app_state: State,
        pre_prompt: AnalysBulkOutSchema,
        openai_client: AsyncOpenAI,
    ):
        """
        запуск в фоне анализа переводов и сохранения в TranslateHelper
        0. получаем список полей для перевода
        1. строим цикл
        """
        chunk = settings.PG_CHUNK
        # 0. получаем список полей для перевода
        if cls.model.__name__ == "Drink":
            fields_core: list = settings.drink_fields
        else:
            fields_core: list = settings.handbooks_fields
        languages = pre_prompt.language
        for field in fields_core:
            condition = and_(
                *(
                    getattr(cls.model, f"{field}{lang}").is_not(None)
                    for lang in (languages.origin_lang.suff, languages.destin_lang.suff)
                )
            )
            fields_name = (
                f"{field}{suffix}"
                for suffix in (languages.origin_lang.suff, languages.destin_lang.suff)
            )
            fields: List = [
                getattr(cls.model, field_name) for field_name in fields_name
            ]
            query = select(*fields).where(condition)

        # 0.1. имя задачи
        task_name: str = (
            f"bg_task_{cls.model.__name__}_{languages.origin_lang.iso}_{languages.destin_lang.iso}"
        )
        logger.info(f"🚀 Начало фоновой синхронизации: {task_name}")
        # 0.2. генерация query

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
