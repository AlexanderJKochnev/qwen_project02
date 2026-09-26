# app.suport.ollama.repository.py
from typing import List, Set, Union

from loguru import logger
from ollama import GenerateResponse, ListResponse
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

# from fastapi import Request
# from app.core.config.database.ollama_async import OllamaClientManager
from app.core.config.project_config import settings

# from app.core.config.database.ollama_async import get_ollama_manager
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.utils.common_utils import jprint
from app.core.utils.pydantic_utils import inst_dict
from app.support.ollama.model import ISOLanguage, Ollama, Prompt, Proption, WriterRule


class LLMRepository:
    def __init__(self):
        self.host = settings.OLLAMA_HOST
        # self.ollama_manager = get_ollama_manager()
        # self.client = AsyncClient(host=self.host)

    async def get_models_list(self) -> ListResponse:
        """получение списка моделей"""
        models_info: ListResponse = await self.ollama_manager.client.list()
        return models_info

    async def del_model(self, model: str):
        return await self.ollama_manager.delete_model(model)

    async def get_translate(self, payload: dict):
        """перевод
        response:
        {
            "model": "gemma2:27b",
            "created_at": "2026-03-05T09:02:43.415959219Z",
            "done": true,
            "done_reason": "stop",
            "total_duration": 1349323407,
            "load_duration": 379073222,
            "prompt_eval_count": 101,
            "prompt_eval_duration": 165122747,
            "eval_count": 6,
            "eval_duration": 796122539,
            "response": "Big White Lake \n",
            "thinking": null,
            "context": [
              106,
              1645,
              108,
              64748,
            ],
            "logprobs": null
          }

        """
        result: GenerateResponse = await self.ollama_manager.generate(**payload)
        return result

    async def check_and_pull(self):
        """Проверяет, есть ли модель, и скачивает её, если нет."""
        print(f"--- Проверка модели {self.model_name} ---")
        models_info = await self.client.list()

        # Проверяем наличие модели в списке установленных
        installed_models = [m["name"] for m in models_info["models"]]

        if any(self.model_name in m for m in installed_models):
            print(f"Модель {self.model_name} уже готова к работе.")
        else:
            print("Модель не найдена. Начинаю скачивание...")
            # stream=True позволяет видеть прогресс скачивания
            async for progress in await self.client.pull(self.model_name, stream=True):
                status = progress.get("status", "")
                completed = progress.get("completed", 0)
                total = progress.get("total", 1)
                percent = (completed / total) * 100 if total > 0 else 0
                print(f"\rСтатус: {status} | Прогресс: {percent:.1f}%", end="")
            print("\nЗагрузка завершена!")

    async def ask(self, prompt: str, system_prompt: str = "Ты — полезный помощник."):
        """Отправляет запрос и возвращает полный ответ."""
        try:
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ]
            response = await self.client.chat(model=self.model_name, messages=messages)
            return response["message"]["content"]
        except Exception as e:
            return f"Ошибка при запросе: {e}"

    async def ask_stream(self, prompt: str):
        """Потоковая генерация (стриминг) для мгновенного вывода."""
        messages = [{"role": "user", "content": prompt}]
        async for part in await self.client.chat(
            model=self.model_name, messages=messages, stream=True
        ):
            content = part["message"]["content"]
            yield content


class OllamaRepository(Repository):
    model = Ollama


class PromptRepository(Repository):
    model = Prompt

    @classmethod
    async def get_roles(cls, data: Union[Set[str], str], session: AsyncSession) -> dict:
        """
        по списку имен ролей получаем роли с описанием
        """
        if isinstance(data, str):
            data = [data]
        query = select(cls.model.id, cls.model.system_prompt, cls.model.role).where(
            Prompt.role.in_(data)
        )
        resp = await session.execute(query)
        prompts: dict = {
            row.role: (row.system_prompt, row.role) for row in resp.all()  # row.id,
        }
        return prompts

    @classmethod
    async def get_role(cls, data: str, session: AsyncSession) -> Union[str, None]:
        query = select(cls.model.system_prompt).where(cls.model.role == data)
        resp = await session.execute(query)
        return resp.scalar_one_or_none()

    @classmethod
    async def get_prompts(cls, names: List[str], session) -> dict:
        """
        names: list список имен промтов
        return: dict {name: prompt}
        """
        query = select(cls.model.role, cls.model.system_prompt).where(
            cls.model.role.in_(names)
        )
        response = await session.execute(query)
        result: dict = {row.role: row.system_prompt for row in response.all()}
        return result


class ProptionRepository(Repository):
    model = Proption

    @classmethod
    async def get_proption(cls, proption: str, session: AsyncSession) -> dict:
        """
        получение настроек по имени
        """
        result: cls.model = await cls.get_by_field_v2({"preset": proption}, session)
        params: dict = inst_dict(result)
        return params

    @classmethod
    async def get_prompts(cls, names: List[str], session) -> dict:
        """
        names: list список имен промтов
        return: dict {name: {}}
        """
        logger.warning(f"{names=}===============")
        m = cls.model
        query = select(
            m
            # m.preset, m.temperature, m.top_p, m.seed)
        ).where(m.preset.in_(names))
        compiled_pg = query.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
        logger.warning(f"{str(compiled_pg)=}")
        response = await session.execute(query)
        rows = response.all()
        row = rows[0]
        print(type(row))  # <class 'sqlalchemy.engine.row.Row'>
        print(len(row))  # 1
        print(row[0])  # <Proption ...>
        print(row.keys())  # ('Proption',)  или  ('proptions',)
        print(dict(row._mapping))  # {'Proption': <Proption ...>}

        logger.warning(f"=={response.all()=}")
        result: dict = {row.preset: row for row in response.all()}
        logger.critical("++++++++++++++++")
        jprint(result)
        return result


class ISOLanguageRepository(Repository):
    model = ISOLanguage

    @classmethod
    async def get_lang2_by_name(cls, session: AsyncSession) -> dict:
        """
        возвращает словарь {'English': 'en', ...}
        """
        query = select(cls.model.name_en, cls.model.iso_639_1)
        resp = await session.execute(query)
        return dict(resp.all())

    @classmethod
    async def get_name_by_lang2(cls, session: AsyncSession) -> dict:
        """
        возвращает словарь {'en': 'English', ...}
        """
        query = select(cls.model.iso_639_1, cls.model.name_en)
        resp = await session.execute(query)
        return dict(resp.all())

    @classmethod
    async def get_langs(cls, data: Union[Set[str], str], session: AsyncSession):
        """
        получение языков
        return: {'english': '', 'russian': '_ru'}
        """
        if isinstance(data, str):
            data = [data]
        query = select(cls.model.name_en, cls.model.iso_639_1).where(
            ISOLanguage.name_en.in_(data)
        )
        resp = await session.execute(query)
        result: dict = dict(resp.all())
        def_lang: str = settings.DEFAULT_LANG
        lang_dict = {
            name: ("" if lang == def_lang else f"_{lang}", lang)
            for name, lang in result.items()
        }
        return lang_dict

    @classmethod
    async def get_prompts(cls, names: List[str], session: AsyncSession):
        """
        получение языков
        names
        """
        if isinstance(names, str):
            data = [names]
        def_lang: str = settings.DEFAULT_LANG
        query = select(cls.model.name_en, cls.model.iso_639_1).where(
            ISOLanguage.name_en.in_(names)
        )
        response = await session.execute(query)
        if not response:
            return None
        return {
            name: {
                "name": name,
                "suff": "" if name == def_lang else "_{iso}",
                "iso": iso,
            }
            for name, iso in response
        }


class WriterRuleRepository(Repository):
    model = WriterRule

    @classmethod
    async def get_user_prompts(
        cls, data: Union[Set[str], str], session: AsyncSession
    ) -> dict:
        """
        получение
        """
        if isinstance(data, str):
            data = [data]
        query = select(
            cls.model.id,
            cls.model.prompt,
            cls.model.name,
            cls.model.subcategory_ids,
        ).where(cls.model.name.in_(data))
        resp = await session.execute(query)
        result: dict = {
            row.name: (
                row.prompt,
                # row.name,
                # row.subcategory_ids,
            )  # row.id,
            for row in resp.all()
        }
        return result

    @classmethod
    async def get_user_prompt(
        cls, data: str, session: AsyncSession
    ) -> Union[str, None]:
        query = select(cls.model.prompt).where(cls.model.name == data)
        resp = await session.execute(query)
        return resp.scalar_one_or_none()

    @classmethod
    async def get_prompts(cls, names: List[str], session) -> dict:
        """
        names: list список имен промтов
        return: dict {name: prompt}
        """
        query = select(cls.model.name, cls.model.prompt).where(
            cls.model.name.in_(names)
        )
        response = await session.execute(query)
        result: dict = {row.name: row.prompt for row in response.all()}
        return result
