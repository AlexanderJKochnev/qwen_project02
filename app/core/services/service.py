# app.core.service/service.py
from abc import ABCMeta
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple, Type, Union

from fastapi import BackgroundTasks, Request
from loguru import logger
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.database.db_async import TrackedAsyncSession
from app.core.config.project_config import settings
from app.core.models.base_model import get_model_by_name

# from app.core.utils.common_utils import jprint
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.schemas.base import BaseModel
from app.core.services.background_service import BackgroundService
from app.core.services.click_service import FullTextSearch
from app.core.services.translate_service2 import TranslateService

# from app.core.services.translate_service import TranslateService
from app.core.types import ModelType
from app.core.utils.common_utils import (
    flatten_dict_with_localized_fields,
    make_paging_dict,
)
from app.core.utils.converters import list_move, str_to_ids_sorted
from app.core.utils.pydantic_utils import (
    inst_dict,
    list_dict,
    make_paginated_response,
)
from app.service_registry import get_search_dependencies, register_service

# joint = ". "
# _REINDEX_LOCK = asyncio.Lock()
# _reindex_task_lock = asyncio.Lock()
# BATCH_SIZE = 500  # Оптимально для баланса память/скорость


class ServiceMeta(ABCMeta):

    def __new__(cls, name, bases, attrs):
        # if not hasattr(cls, '_registry'):
        #     cls._registry = {}

        new_class = super().__new__(cls, name, bases, attrs)
        # Регистрируем сам класс, а не его экземпляр
        if not attrs.get("__abstract__", False):
            key = name.lower().replace("service", "")
            register_service(key, new_class)
            # cls._registry[key] = new_class  # ← Сохраняем класс!
            # print(f"✅ Зарегистрирован сервис: {name} -> ключ: '{key}'")
        return new_class


class Service(
    BackgroundService,
    TranslateService,
    metaclass=ServiceMeta,
):
    """
    Base Service Layer
    """

    __abstract__ = True
    model: ModelType
    repository: Repository
    chunk_size = settings.PG_CHUNK
    # список уникальных полей по которым однозначно идентифицируется запись
    default: list = ["name"]
    # список полей исключенных из fts индексации
    skip_keys = {
        "id",
        "created_at",
        "updated_at",
        "alc",
        "sugar",
        "age",
        "sparkling",
        "subcategory_id",
        "sweetness_id",
        "source_id",
        "producer_id",
        "vintageconfig_id",
        "classification_id",
        "designation_id",
        "site_id",
        "parcel_id",
        "category_id",
        "drink_id",
        "food_id",
        "superfood_id",
        "varietal_id",
        "percentage",
    }

    @staticmethod
    def lang_sorted(lang: str) -> tuple:
        """
        сортирует списки языков и возвращает список языковых суффиксов где на 1 месте lang
        lang - требуемый язык
        source - список языков
        """
        source = settings.LANGUAGES
        default_lang = settings.DEFAULT_LANG
        tmp: list = source[:]
        tmp.remove(lang)
        tmp.insert(0, lang)
        return tuple("" if lang == default_lang else f"_{lang}" for lang in tmp)

    @classmethod
    def lang_suffix_list(cls, source: list) -> list:
        """
        конверирует лист вида ['en', 'ru', 'fr',...]
        в ['', '_ru', '_fr', ...]
        """
        default_lang = settings.DEFAULT_LANG
        return ["" if lang == default_lang else f"_{lang}" for lang in source]

    @classmethod
    def lang_suffix_dict(cls, source: list) -> Dict[Any, List]:
        """
        комбинация lang_suffix_list и list_move
        возвращает:
        {'en': ('', ('en', 'ru', 'fr'), ),...}
        """
        return {key: (cls.lang_suffix_list(list_move(source, key))) for key in source}

    @classmethod
    async def get_instance(
        cls,
        data_dict: dict,
        session: AsyncSession,
        default: List = None,
    ):
        """получение instance для методов get(update)_or_create"""
        # значения ключевых полей для поиска
        if not default:
            default = cls.default
        lookup_dict = {key: val for key, val in data_dict.items() if key in default}
        # поиск существующей записи по совпадению объектов по уникальным полям
        instance = await cls.repository.get_by_fields(lookup_dict, session)
        return instance

    @classmethod
    async def search_content_filling(cls, obj: Type[ModelType]) -> Type[ModelType]:
        """
        ЗАГЛУШКА
        при наличии поля search_content
        собирает все тектовые поля в текущей модели и всех связанных
        склеивает, удаляет повторы, заменяет умляуты
        сохраняет в базу данных значение поля search_content
        ЗАМЕНА reindex_items
        """
        return obj

    @classmethod
    async def create(
        cls,
        data_dict: BaseModel | dict,
        session: TrackedAsyncSession,
        **kwargs,
    ) -> dict:
        """create & return record"""
        # удаляет пустые поля
        model = cls.model
        if not isinstance(
            data_dict, dict
        ):  # проверка и преобразование если вызов не через базовый роутер
            data_dict = data_dict.model_dump(exclude_unset=True)
        obj = model(**data_dict)
        result: Type[ModelType] = await cls.repository.create(obj, session)
        # обновляет поле search_content
        # result: Type[ModelType] = await cls.search_content_filling(obj)
        await session.flush()
        id = obj.id
        if result:
            await cls.pre_run_background_task(id, 2, session=session)
        return inst_dict(result)

    @classmethod
    async def create_bulk(
        cls,
        request: Request,
        data_list: List[dict],
        session: AsyncSession,
        **kwargs,
    ) -> dict:
        """
        быстрое массовое добавление записей из словаря БЕЗ RELATIONS
        обязательно должен быть список словарей, но если словари не соотвествуют схеме = метод упадет
        поэтому на сервис layer лучше валидировать или иным способом обеспечить соответствие контракту
        data = [
            {"email": "user1@example.com", "username": "user1", "status": "active"},
            {"email": "user2@example.com", "username": "user2", "status": "pending"},
            {"email": "user3@example.com", "username": "user3", "status": "active"},
        ]
        """
        # instance_list = [model(**data) for data in data_list]
        result: dict = await cls.repository.bulk_create(data_list, session)
        return result

    @classmethod
    async def get_or_create(
        cls,
        request: Request,
        data_dict: Union[BaseModel, dict],
        session: TrackedAsyncSession,
    ) -> Tuple[dict, bool]:
        """
        создание или получение записи соотвествующей полученным данным (уникальные поля/соствной индекс)
        """
        if not isinstance(data_dict, dict):
            data_dict = data_dict.model_dump(exclude_unset=True)
        result, created = await cls.repository.get_or_create(
            data_dict, cls.default, session
        )
        if created:
            if result:
                background_tasks = session._background_tasks
                id = result.id
                await cls.pre_run_background_task(id, 2, session=session)
        return inst_dict(result), created

    @classmethod
    async def get_or_create_old(
        cls,
        request: Request,
        data_dict: Union[BaseModel, dict],
        session: AsyncSession,
        default: List[str] = None,
        **kwargs,
    ) -> Tuple[dict, bool]:
        """
        находит или создaет запись
        возвращает instance и True (запись создана) или False (запись существует)
        """
        try:
            model = cls.model
            repository = cls.repository
            # проверка и преобразоваие исходных данных в словарь
            if not isinstance(data_dict, dict):
                # если исходные данные не словарь
                data_dict: dict = data_dict.model_dump(exclude_unset=True)
            # поиск в базе данных существующей записи
            if default is None:
                default = cls.default
            default_dict: dict = {
                key: val for key, val in data_dict.items() if key in default
            }

            instance: Type[ModelType] = await repository.get_by_fields(
                default_dict, session
            )
            if instance:  # запись найдена
                return inst_dict(instance), False
            # запись не найдена - создаем
            instance: dict | Type[ModelType] = await cls.create(data_dict, session)
            if isinstance(instance, dict):
                return instance, True
            else:
                return inst_dict(instance), True
        except IntegrityError as e:
            await session.rollback()
            raise Exception(f"Integrity error: {e}")
        except Exception as e:
            await session.rollback()
            raise Exception(f"UNKNOWN_ERROR: {str(e)}") from e

    @classmethod
    async def create_relation(
        cls,
        request: Request,
        data: BaseModel,
        session: AsyncSession,
        **kwargs,
    ) -> dict:
        """
        создание записей из json - со связями, если нет связей - просто get_or_create
        """
        model = cls.model
        repository = cls.repository
        parent: str = kwargs.get("parent")
        parent_repo = kwargs.get("parent_repo")
        parent_model = kwargs.get("parent_model")
        parent_service = kwargs.get("parent_service")
        # pydantic model -> dict & exclude parent
        data_dict: dict = data.model_dump(exclude={parent}, exclude_unset=True)
        # get parent pydantic model, get_or_create parent_id, add parent_id to data_dict
        if parent_data := getattr(data, parent):
            result, _ = await parent_service.get_or_create(parent_data, session)
            data_dict[f"{parent}_id"] = result.id
        # get_or_create
        result, _ = await cls.get_or_create(request, data_dict, session)
        return result

    @classmethod
    async def get(
        cls,
        request: Request,
        ater_date: datetime,
        page: int,
        page_size: int,
        session: AsyncSession,
    ) -> Dict[str, Any]:
        # Запрос с загрузкой связей и пагинацией
        skip = (page - 1) * page_size
        items, total = await cls.repository.get(ater_date, skip, page_size, session)
        # items_dict = [item.to_dict_fast() for item in items]
        items_dict = list_dict(items)
        result = make_paginated_response(items_dict, total, page, page_size)
        return result

    @classmethod
    async def get_all(
        cls,
        request: Request,
        after_date: datetime,
        session: AsyncSession,
        limit: int = 20,
    ) -> Optional[List[dict]]:
        # Запрос с загрузкой связей -  возвращает список
        items: List[ModelType] = await cls.repository.get_all(
            after_date, session, limit
        )
        return list_dict(items)
        # items_dict = [item.to_dict_fast() for item in items]
        # return items_dict

    @classmethod
    async def get_full(
        cls,
        request: Request,
        session: AsyncSession,
        limit: int = 20,
    ) -> Optional[List[dict]]:
        # Запрос с загрузкой связей -  возвращает список
        result = await cls.repository.get_full(session, limit)
        return list_dict(result)

    @classmethod
    async def get_full_with_pagination(
        cls,
        request: Request,
        page: int,
        page_size: int,
        session: AsyncSession,
    ) -> Dict[str, Any]:
        # Запрос с загрузкой связей и пагинацией
        skip = (page - 1) * page_size
        items, total = await cls.repository.get_full_with_pagination(
            skip, page_size, session
        )
        items = list_dict(items)
        result = make_paginated_response(items, total, page, page_size)
        return result

    @classmethod
    async def get_by_id(
        cls,
        request: Request,
        id: int,
        session: AsyncSession,
    ) -> Optional[Dict]:
        """Получение записи по ID с автоматическим переводом недостающих локализованных полей"""
        result = await cls.repository.get_by_id(id, session)
        res = inst_dict(result)
        return res

    @classmethod
    async def get_by_ids(
        cls,
        request: Request,
        ids: str | List[int],
        session: AsyncSession,
    ) -> Optional[List[Dict]]:
        """
        получение набора записей по набору ids
        """
        # удаляет повторы сохраняет порядок
        ids_sorted = str_to_ids_sorted(ids)
        result = await cls.repository.get_by_ids(ids_sorted, session)
        return list_dict(result)

    @classmethod
    async def patch(
        cls,
        request: Request,
        id: Union[int, Any],
        data_dict: dict | BaseModel,  # строго dict валидированный!
        background_tasks: BackgroundTasks,
        session: AsyncSession,
    ) -> Dict:
        """
        Редактирование записи по ID или instance
        Возвращает dict с результатом операции
        """
        try:
            if not isinstance(
                data_dict, dict
            ):  # проверка и преобразование если вызов не через базовый роутер
                data_dict = data_dict.model_dump(exclude_unset=True)
            # Выполняем обновление
            result: bool = await cls.repository.patch(id, data_dict, session)
            # запускаем обновление связанных записей и индексов в background
            if result:
                await cls.pre_run_background_task(id, 1, session=session)
            return {
                "result": result,
            }
        except Exception as e:
            logger.error(f"ошибка обновления записи. {str(e)}")
            raise e

    @classmethod
    async def delete(
        cls,
        request: Request,
        id: int,
        background_tasks: BackgroundTasks,
        session: AsyncSession,
    ) -> bool:
        instance = await cls.repository.get_by_id(id, session)
        response = await cls.repository.delete(instance, session)
        # здесь НЕ запускаем pre run background_task потому что
        # если есть зависимые записи - удалить не даст, а если нет - то search_source обновлять не где
        # patch достаточно
        return response

    @classmethod
    async def search(
        cls,
        request: Request,
        search: str,
        page: int,
        page_size: int,
        session: AsyncSession,
    ) -> Dict[str, Any]:
        """
        базовый поиск с пагинацией
        1. search_fuzzy - собственно поиск и получение списка ids - ПЕРЕГРУЗИТЬ ДЛЯ ТЕХ МОДЕЛЕЙ КОТОРЫЕ ИСПОЛЬЗУЮТ
           а используют в основном НЕ справочники
        2. repository.get_by_ids - получение списка instances - при необходимости может быть переопределен если нужны
        данные из связанных таблиц например
        3. если результаты методы также должны быть изменены - переопределить с вызовом super().
        """
        skip = (page - 1) * page_size
        ids, total = await cls.search_fuzzy(session, search, page_size, skip)
        if ids:
            result: List[ModelType] = await cls.repository.get_by_ids(ids, session)
            items = list_dict(result)
            return make_paginated_response(items, total, page, page_size)
        else:
            return {}

    @classmethod
    async def search_all(
        cls,
        request: Request,
        search: str,
        session: AsyncSession,
        limit: int = 20,
    ) -> Optional[List[Dict]]:
        """
        базовый поиск без пагинации
        """
        ids, _ = await cls.search_fuzzy(session, search, limit)
        if ids:
            result: List[ModelType] = await cls.repository.get_by_ids(ids, session)
            return list_dict(result)
        else:
            return []

    @classmethod
    async def get_list_view_page(
        cls,
        request: Request,
        search: str | None,
        page: int,
        page_size: int,
        session: AsyncSession,
        lang: str,
    ) -> Dict[str, Any]:
        # Запрос с загрузкой связей и пагинацией
        skip = (page - 1) * page_size
        if search:
            # для справочников см search_unaccent_repository.py search
            items, total = await cls.repository.search(search, skip, page_size, session)
        else:
            items, total = await cls.repository.get_full_with_pagination(
                skip, page_size, session
            )
        list_fields = ["name"]
        result = [
            flatten_dict_with_localized_fields(obj.to_dict_fast(), list_fields, lang)
            for obj in items
        ]
        result = make_paginated_response(result, total, page, page_size)
        return result

    @classmethod
    async def get_list_view(
        cls,
        request: Request,
        lang: str,
        session: AsyncSession,
    ) -> List[dict]:
        # Запрос с загрузкой связей и без пагинации
        rows = await cls.repository.get_list(session)
        list_fields = ["name"]
        result = [
            flatten_dict_with_localized_fields(obj.to_dict_fast(), list_fields, lang)
            for obj in rows
        ]
        return result

    @classmethod
    async def get_detail_view(
        cls,
        request: Request,
        lang: str,
        id: int,
        session: AsyncSession,
    ) -> dict:
        """Получение и обработка записи по ID с автоматическим переводом недостающих локализованных полей"""
        detail_fields = settings.DETAIL_VIEW
        obj = await cls.repository.get_by_id(id, session)
        result = flatten_dict_with_localized_fields(inst_dict(obj), detail_fields, lang)
        return result

    @classmethod
    def is_dependencies(cls, ParentModel: ModelType) -> bool:
        """
        проверяет, входит ли эта модель в реестр зависимых от индексируемой модели
        и если входит - возвращает индексируемую (главную) модель
        ParentModel - модель зависимость от которой проверяется
        """
        path: str = get_search_dependencies(cls.model)
        if not path:
            return False
        res = path.split(".")[-1].capitalize()
        return res == ParentModel

    @classmethod
    async def reindexation(cls, session: TrackedAsyncSession):
        """
        полная переиндексация
        проверить как это работает в рамках исправдения Background repo
        """
        return await cls.repository.full_reindexation(session)

        logger.warning("full reindexation")
        """
        await cls.item_search_content_sync_background(
            session_factory=DatabaseManager.session_maker,
            background_tasks=background_tasks,
            start_model=None,
            start_id=None,
            path_str=None,
            skip_keys=cls.skip_keys,
        )
        """
        # app_state = session._app_state
        # app_state = request.app.state
        # await cls.indexation_sync_background(None, None, cls.skip_keys, 1)
        # return True

        await cls.item_search_content_sync_background(
            session=session,
            start_model=None,
            start_id=None,
            skip_keys=cls.skip_keys,
            type_action=1,
            # app_state=app_state,
            # background_tasks=background_tasks,
        )
        return True

    @classmethod
    async def pre_run_background_task(
        cls,
        id: int | list,
        type_action: int,  # 1: update, 2: create, ...
        *,
        request: Request = None,
        background_tasks: BackgroundTasks = None,
        session: TrackedAsyncSession = None,
    ):
        """
        готовит к запуску задачу в background
            * полная индексация
            * обновление справочников
            обновление drink
            создание item
            обновление item.drink_id
        """
        return True  # отключена инжексация старая
        await cls.indexation_sync_background(
            cls.model.__name__, id, cls.skip_keys, type_action
        )
        """
        app_state = session._app_state
        background_tasks = background_tasks or session._background_tasks
        await cls.item_search_content_sync_background(
            # session_factory=DatabaseManager.session_maker,
            session=session,
            start_model=cls.model,
            start_id=id,
            skip_keys=cls.skip_keys,
            type_action=type_action,
            # app_state=app_state,
            # background_tasks=background_tasks,
        )
        """
        logger.warning("background_tasks.add_task: status: ok")
        return True

    @classmethod
    async def clicksearch(
        cls,
        request: Request,
        search: str,
        mode: str,
        page: int,
        page_size: int,
        session: AsyncSession,
        ch_client,
        table: str = "items_search",
    ):
        """поиск searh thru click - УДАЛИТЬ ПОТОМ ПОКА ПОИСК ПО CLICK SEARCH неподошел"""
        # 0. запрос в clickhouse
        click_service = FullTextSearch
        click: tuple = await click_service.search(search, table, ch_client, mode)
        if click:
            total = len(click)
            ids = click[(page - 1) * page_size : page * page_size]
            response = await cls.repository.get_by_ids(ids, session)
            result = make_paging_dict(response, page, page_size, total)
            return result
        else:
            return []

    @classmethod
    async def get_by_field(
        cls,
        request: Request,
        filter: dict,
        session: AsyncSession,
    ) -> Optional[dict]:
        """
        поиск единственного значения по уникальному полю/полям
        на входе {'field_name': value, ...}
        """
        response = await cls.repository.get_by_field_v2(filter, session)
        return inst_dict(response)

    @classmethod
    async def get_list_by_field_v2(
        cls,
        request: Request,
        filter: dict,
        session: AsyncSession,
    ):
        """
        возвращает список без пагинации instances по фильтру НЕ УНИКАЛЬНЫХ ЗНАЧЕНИЙ
        на входе {'field_name': value, ...}
        session.scalars(stmtp) -> result.all() -> List[ModelType]
        """
        response = await cls.repository.get_list_by_field_v2(filter, session)
        return list_dict(response)

    @classmethod
    async def get_with_filter_simple(
        cls,
        request: Request,
        background_tasks: BackgroundTasks,
        session: AsyncSession,
        related_model_name: str,
        filters: Dict,
        page: int = 1,
        page_size: int = 20,
        query_type: int = 0,
    ) -> Dict:
        """
        фильтрация по relationships model fields
        если связи model - related_model не существует - будет ошибка
        query_type типа запроса
        0 - голый
        1 - short
        2 - full
        """
        related_model = get_model_by_name(related_model_name)
        skip = (page - 1) * page_size
        items, total = await cls.repository.get_with_filter_simple(
            session, related_model, filters, skip, page_size, query_type
        )
        items_dict = list_dict(items)
        result = make_paginated_response(items_dict, total, page, page_size)
        return result

    @classmethod
    async def get_with_filter_complex(
        cls,
        request: Request,
        session: AsyncSession,
        related_model_name: str,
        filters: Dict,
        root_filter: Dict,
        page: int = 1,
        page_size: int = 20,
        query_type: int = 0,
    ) -> dict:
        """
        фильтрация по relationships model fields
        если связи model - related_model не существует - будет ошибка
        query_type типа запроса
        0 - голый
        1 - short
        2 - full
        """
        related_model = get_model_by_name(related_model_name)
        skip = (page - 1) * page_size
        items, total = await cls.repository.get_with_filter_complex(
            session,
            related_model,
            filters,
            root_filter,
            skip,
            page_size,
            query_type,
        )
        items_dict = list_dict(items)
        result = make_paginated_response(items_dict, total, page, page_size)
        return result

    @classmethod
    async def get_datas(
        cls,
        request: Request,
        search: str,
        session: AsyncSession,
        **kwargs,
    ) -> ModelType:
        """
        используется в OllamaService - получение данных из нескольких сервисов
        получение данных из базы данных (модель, prompt)
        сделать кэширование
        """
        repo = cls.repository
        if search.isnumeric():
            response: ModelType = await repo.get_by_id(int(search), session)
        else:
            field = kwargs.get("field", "name")
            response: ModelType = await repo.get_by_field(
                field, search, session, **kwargs
            )
            # order_by='size', asc=True, equa='icontains'
        if not response:
            raise ValueError(f'LLM model "{search}" not found')
        return response

    @classmethod
    async def search_fuzzy(
        cls,
        session: AsyncSession,
        search_phrase: str,
        limit: int = 10,
        offset: int = 0,  # отсчет начинается с 1 страницы
    ) -> Tuple[List[int], int]:
        """
        это поисковый двигатель: актуален для справочников
        для drink itmes -переопределеить
        возвращает список ids и общее кол-во записей
        """
        return await cls.repository.search_fuzzy(search_phrase, offset, limit, session)

    @classmethod
    async def search_display_name(
        cls,
        search: str,
        session: AsyncSession,
        limit: int = 20,
    ) -> Optional[List[Dict]]:
        """
        базовый поиск без пагинации
        """
        ids, _ = await cls.search_fuzzy(session, search, limit)
        logger.warning(f"{ids=}")
        if ids:
            result: List[Tuple] = await cls.repository.get_display_name_by_ids(
                ids, session
            )
            logger.pretty(result)
            return result
        else:
            return []
