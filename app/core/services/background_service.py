# app.core.service.background_service.py
import asyncio
from typing import Any, Dict, List, Tuple, Type
from starlette.datastructures import State
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.click_async import ch_manager
from app.core.config.database.db_async import db_manager
from app.core.config.project_config import settings
from app.core.models.base_model import get_model_by_name
from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
    ClickHouseRepositoryFactory,
)
from app.core.repositories.search_repository import SearchCHRepository
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.types import ModelType
from app.core.utils.background_tasks import (
    background_unique,
    background_unique_with_async,
    redis_background_task,
    with_async_session,
)
from app.core.utils.fts_tokenizer import tokenized_string
from app.core.utils.logger_decorators import log_progress
from app.core.utils.reindexation import extract_text_optimized
from app.dependencies import get_clickhouse_repository_factory
from app.service_registry import get_repo, get_search_dependencies

"""
    ДЛЯ ПРИМЕРА - НАСЛЕДОВАТЬ ЕГО НЕ ОБЯЗАТЕЛЬНО
    ПРИМЕНЯЙ К ЛЮБОМУ МЕТОДУ @background_unique_with_async
    И ЗАПУСКАЙ ЕГО В background
    условия
    в аргументах должно быть
    *,
    ... любые аргументы
    session: TrackedAsyncSession,
    app_state: State = None
    
    все аргументы передаются как kwargs
"""


class BackgroundService:
    """
    НИЖЕ ПРОСТО ПРИМЕРЫ - НА САМОМ ДЕЛЕ ИСПОЛЬЗУЯ ДЕКОРАТОР
    @background_unique_with_async
    run_sync_background:            запуск фоновой синхронизации
        _get_item_drink_pairs:      Получаем ID пар ITEM_ID, DRINK_ID для обработки (индекс hash)
        _process_pairs:             Обработка пар ITEM_ID, DRINK_ID
            _load_drinks_batch:     Получение данных для чанка (словарь {drink_id: drink_dict}
            _process_chunk:         Обработка чанка
                extract_text_optimized:     Извлечение текста из словаря
                tokenized_string            Нормализация текста
            _bulk_update_items:     Сохранение результата
    """

    chunk_size = settings.PG_CHUNK
    model: ModelType
    repository: Repository

    @classmethod
    @redis_background_task
    async def indexation_sync_background(
        cls,
        start_model_name: str,
        start_id: int | List[int],
        skip_keys: set,
        type_action: int,  # 1: update, 2: create, ...
    ):
        """
        Точка входа для фоновой синхронизации поля search_content модели Item

        если start_model = None: полная реиндексация
        skip_keys: список полей не участвующих в индексе (все нетекстовые поля + текстовые не нужные дл поиска
        если такие есть.
        0.0. есть модель -> 0.1. , нет модели -> 2.0
        1.1. определяем модель: Item, Drink, остальные Handbooks
        1.2. Если Item/Drink: определяем тип запроса: Create, Update
        1.3. Если Handbooks: определяем path
        1.4. Выход Item.Update or Drink.Update or Hanbook. no path
        2.0  Получение пар item.id:drink.id

        """
        # список методов получения пар item-drink
        get_pairs_source: dict = {
            1: cls._get_item_drink_pairs_,
            2: cls._get_item_drink_by_drink_,
            3: cls._get_item_drink_by_item_,
        }
        # на входе может быть как один id (update/create) так и несколко (bulk update/create)
        if isinstance(start_id, int):
            start_id: List = [start_id]

        if start_model_name:
            start_model = get_model_by_name(start_model_name)
            # если есть стартовая модель - делаем выборку пар item-drinks зависящих от ids этой модели
        else:
            start_model = None
        if start_model:
            match start_model.__name__:
                case "Drink":
                    if type_action != 1:
                        logger.info("Ничего нет для индексации. Drink")
                        return None
                    path_str = None
                    get_pair = get_pairs_source.get(2)
                case "Item":
                    if type_action != 2:
                        logger.info("Ничего нет для индексации. Item")
                        return None
                    path_str = None
                    get_pair = get_pairs_source.get(3)
                case _:
                    path_str = cls.get_path(start_model)
                    if path_str is None:
                        logger.info("Ничего нет для индексации.")
                        return None
                    get_pair = get_pairs_source.get(1)
            task_name = f"{start_model}_{start_id[0:3]}..."
        else:  # если модели нет - тотальная реиндексация
            task_name = "full_reindexation"
            path_str = None

        logger.info(f"🚀 Начало фоновой синхронизации: {task_name}")
        # 00. объявляем переменные
        search_repo = SearchCHRepository()
        item_model: ModelType = get_model_by_name("Item")
        drink_model: ModelType = get_model_by_name("Drink")
        item_repository: Type[Repository] = get_repo("Item")
        drink_repository: Type[Repository] = get_repo("Drink")
        ch_repo: ClickHouseRepository = await cls.prepare_ch_repo_redis(item_model)
        # 0. проверяем входит ли изменяемая модель в стек зависимости Item -> если нет, то выход
        # if not cls.is_items_child(start_model):
        #     return
        # 1. получение списка пар (item.id, drink.id)
        async with db_manager.session_maker() as session:
            pairs: List[Tuple[int, int]] = await get_pair(
                session, start_model, start_id, path_str, item_model
            )
            updated_count = 0
            if pairs:
                logger.info(f"📊 Найдено {len(pairs)} записей для обработки")
                # Обрабатываем с прогресс-баром
                async for weight in cls._process_pairs_(
                    # request,
                    session,
                    pairs,
                    skip_keys,
                    ch_repo,
                    drink_model,
                    item_model,
                    search_repo,
                    drink_repository,
                    item_repository,
                    total=len(pairs),
                ):
                    updated_count += weight
            else:
                logger.warning(f"⚠️ Нет данных для синхронизации: {task_name}")
        return updated_count

    @classmethod
    @background_unique_with_async
    async def item_search_content_sync_background(
        cls,
        *,  # <--- ВСЕ аргументы ниже можно передать ТОЛЬКО по имени (как kwargs)
        session,  # Сюда декоратор запишет готовую сессию
        start_model,
        start_id: int | List[int],
        skip_keys: set,
        type_action: int,  # 1: update, 2: create, ...
        app_state: State = None,
    ):
        """
        Точка входа для фоновой синхронизации поля search_content модели Item
        для других фоновых задача - использовать как пример

        если start_model = None: полная реиндексация
        skip_keys: список полей не участвующих в индексе (все нетекстовые поля + текстовые не нужные дл поиска
        если такие есть.
        0.0. есть модель -> 0.1. , нет модели -> 2.0
        1.1. определяем модель: Item, Drink, остальные Handbooks
        1.2. Если Item/Drink: определяем тип запроса: Create, Update
        1.3. Если Handbooks: определяем path
        1.4. Выход Item.Update or Drink.Update or Hanbook. no path
        2.0  Получение пар item.id:drink.id

        """
        # список методов получения пар item-drink
        get_pairs_source: dict = {
            1: cls._get_item_drink_pairs_,
            2: cls._get_item_drink_by_drink_,
            3: cls._get_item_drink_by_item_,
        }
        # на входе может быть как один id (update/create) так и несколко (bulk update/create)
        if isinstance(start_id, int):
            start_id: List = [start_id]

        if (
            start_model
        ):  # если есть стартовая модель - делаем выборку пар item-drinks зависящих от ids этой модели
            match start_model.__name__:
                case "Drink":
                    if type_action != 1:
                        logger.info("Ничего нет для индексации. Drink")
                        return None
                    path_str = None
                    get_pair = get_pairs_source.get(2)
                case "Item":
                    if type_action != 2:
                        logger.info("Ничего нет для индексации. Item")
                        return None
                    path_str = None
                    get_pair = get_pairs_source.get(3)
                case _:
                    path_str = cls.get_path(start_model)
                    if path_str is None:
                        logger.info("Ничего нет для индексации.")
                        return None
                    get_pair = get_pairs_source.get(1)
            task_name = f"{start_model}_{start_id[0:3]}..."
        else:  # если модели нет - тотальная реиндексация
            task_name = "full_reindexation"
            path_str = None

        logger.info(f"🚀 Начало фоновой синхронизации: {task_name}")
        # 00. объявляем переменные
        search_repo = SearchCHRepository()
        item_model: ModelType = get_model_by_name("Item")
        drink_model: ModelType = get_model_by_name("Drink")
        item_repository: Type[Repository] = get_repo("Item")
        drink_repository: Type[Repository] = get_repo("Drink")
        ch_repo: ClickHouseRepository = await cls.prepare_ch_repo(app_state, item_model)
        # 0. проверяем входит ли изменяемая модель в стек зависимости Item -> если нет, то выход
        # if not cls.is_items_child(start_model):
        #     return
        # 1. получение списка пар (item.id, drink.id)
        pairs: List[Tuple[int, int]] = await get_pair(
            session, start_model, start_id, path_str, item_model
        )
        if not pairs:
            logger.warning(f"⚠️ Нет данных для синхронизации: {task_name}")
            return
        logger.info(f"📊 Найдено {len(pairs)} записей для обработки")
        # Обрабатываем с прогресс-баром
        updated_count = 0
        async for weight in cls._process_pairs_(
            # request,
            session,
            pairs,
            skip_keys,
            ch_repo,
            drink_model,
            item_model,
            search_repo,
            drink_repository,
            item_repository,
            total=len(pairs),
        ):
            updated_count += weight

        return updated_count

    @classmethod
    async def _get_item_drink_by_item_(
        cls,
        session: AsyncSession,
        current_model,
        start_id: List[int],
        path_str: str | None,
        item_model,
    ):
        """
        Возвращает список пар [(item_id, drink_id), ...] по drink_ids (список id)
        для модеkb Item
        """
        logger.warning("_get_item_drink_by_item_")
        stmt = select(item_model.id, item_model.drink_id).where(
            item_model.id.in_(start_id)
        )
        result = await session.execute(stmt)
        pairs = [(item_id, drink_id) for item_id, drink_id in result.all()]
        logger.debug(f"📋 Получено {len(pairs)} пар Item-Drink")
        return pairs

    @classmethod
    async def _get_item_drink_by_drink_(
        cls,
        session: AsyncSession,
        current_model,
        start_id: List[int],
        path_str: str | None,
        item_model,
    ):
        """
        Возвращает список пар [(item_id, drink_id), ...] по drink_ids (список id)
        если меняется модель DRINK
        """
        logger.warning("_get_item_drink_by_drink_")
        stmt = select(item_model.id, item_model.drink_id).where(
            item_model.drink_id.in_(start_id)
        )
        result = await session.execute(stmt)
        pairs = [(item_id, drink_id) for item_id, drink_id in result.all()]
        logger.debug(f"📋 Получено {len(pairs)} пар Item-Drink")
        return pairs

    @classmethod
    def get_path(cls, model: ModelType) -> str:
        """
        0. проверяем входит ли изменяемая модель в стек зависимости Item -> если нет, то выход
        """
        path: str = get_search_dependencies(model)  # category.subcategory.drink.item
        if not path or path.split(".")[-1].capitalize() != "Item":
            return None
        return path

    @classmethod
    async def _get_item_drink_pairs_(
        cls,
        session: AsyncSession,
        current_model,
        start_id: List[int],
        path_str: str | None,
        item_model,
    ) -> List[Tuple[int, int]]:
        """
        Возвращает список пар [(item_id, drink_id), ...]
        если current_model == None - полная переиндексация
        ДЛЯ patch
        """
        logger.warning("_get_item_drink_pairs_")
        try:
            # Строим запрос
            start_id = start_id[0]
            if current_model:
                stmt = cls.repository.get_item_drink(start_id)
                logger.debug(
                    f"🔍 Выполнение запроса для {current_model.__name__}.{start_id}"
                )
            else:
                logger.warning("full reindexation")
                stmt = select(item_model.id, item_model.drink_id).where(
                    item_model.drink_id.isnot(None)
                )
            result = await session.execute(stmt)
            pairs = [(item_id, drink_id) for item_id, drink_id in result.all()]
            logger.debug(f"📋 Получено {len(pairs)} пар Item-Drink")
            return pairs

        except Exception as e:
            logger.error(f"Ошибка получения пар: {e}")
            raise

    @classmethod
    @log_progress(every_percent=5, unit="зап", sleep_between=0.01)
    async def _process_pairs_(
        cls,
        session: AsyncSession,
        pairs: list,
        skip_keys: set,
        ch_repo,
        drink_model,
        item_model,
        search_repo,
        drink_repository,
        item_repository,
    ):
        """
        Async-генератор. На каждом чанке:
          - грузит drinks, считает updates, пишет в БД и ClickHouse;
          - yield-ит размер чанка (вес) — для прогресса в декораторе.

        Требует прокрутки: async for _ in _process_pairs_(..., total=len(pairs)): pass

        _load_drinks_batch
        _process_chunk
        _bulk_update_items
        Обрабатывает пары (item_id, drink_id) с логированием прогресса
        pairs = [(item_id, drink_id), ...]

        skip_keys: список полей не участвующих в индексе
        """
        for i in range(0, len(pairs), cls.chunk_size):
            chunk = pairs[i : i + cls.chunk_size]

            drinks = await cls._load_drinks_batch_(
                session, chunk, drink_model, drink_repository
            )
            chunk_updates = cls._process_chunk_(chunk, drinks, skip_keys)

            if not chunk_updates:
                continue

            await item_repository.bulk_update(chunk_updates, session, model=item_model)
            ids = [a["id"] for a in chunk_updates]
            await item_repository.update_insert(ch_repo, session, ids)

            yield len(chunk_updates)

    @classmethod
    async def _load_drinks_batch_(
        cls,
        session: AsyncSession,
        chunk: list,
        drink_model: ModelType,
        drink_repository,
    ) -> Dict[Any, Dict]:
        """
        Загружает Drink данные для чанка пар
        Возвращает словарь {drink_id: drink_dict}
        """

        # Получаем уникальные drink_id
        drink_ids = list(set([drink_id for _, drink_id in chunk]))
        stmt = drink_repository.get_query()
        # Загружаем Drink объекты
        stmt = stmt.where(drink_model.id.in_(drink_ids))
        result = await session.execute(stmt)
        # Превращаем в словари (unique - только уникальные)
        drinks = {drink.id: drink.to_dict_fast() for drink in result.unique().scalars()}
        # drinks = {drink.id: drink.to_dict_fast() for drink in result.scalars()}
        logger.debug(f"📦 Загружено {len(drinks)} Drink записей")
        return drinks

    @classmethod
    def _process_chunk_(cls, chunk: list, drinks: dict, skip_keys: set) -> List[dict]:
        """
        Обрабатывает чанк пар
        skip_keys: список полей не участвующих в индексе
        результат [{'id': item_id, 'search_content': 'bla bla bla'}, ...]
        """
        updates = []

        for item_id, drink_id in chunk:
            drink_dict = drinks.get(drink_id)

            if not drink_dict:
                logger.debug(f"⚠️ Drink {drink_id} не найден для Item {item_id}")
                continue

            # Извлекаем текст, удаляем мусор / токенизируем
            try:
                content: str = tokenized_string(
                    extract_text_optimized(drink_dict, skip_keys)
                )
            except Exception as e:
                logger.error(f"Ошибка извлечения текста для Drink {drink_id}: {e}")
                content = ""
            # Готовим обновление
            updates.append({"id": item_id, "search_content": content})
        return updates

    @classmethod
    async def _bulk_update_items(cls, session: AsyncSession, updates: list, item_model):
        """Массовое обновление Item полей"""
        if not updates:
            return

        # Получаем все Item одним запросом
        item_ids = [u["id"] for u in updates]
        stmt = select(item_model).where(item_model.id.in_(item_ids))
        result = await session.execute(stmt)
        items = {item.id: item for item in result.scalars()}

        # Обновляем поля
        updated = 0
        for upd in updates:
            item = items.get(upd["id"])
            if item:
                item.search_content = upd["search_content"]
                updated += 1

        await session.flush()
        logger.debug(f"✏️ Обновлено Item: {updated}/{len(updates)}")

    @staticmethod
    def extract_text_optimized(data: Any, skip_keys: set = None) -> str:
        """
        Извлекает текст из глубоко вложенных словарей
        Без рекурсии, через стек
        """
        if skip_keys is None:
            skip_keys = {
                "id",
                "created_at",
                "updated_at",
                "deleted_at",
                "version",
                "is_deleted",
            }

        parts = []
        stack = [data]

        while stack:
            current = stack.pop()

            if isinstance(current, dict):
                for key, value in current.items():
                    if key not in skip_keys:
                        if isinstance(value, (dict, list)):
                            stack.append(value)
                        elif isinstance(value, str) and value.strip():
                            # Быстрая очистка строки
                            cleaned = (
                                value.replace("\n", " ")
                                .replace("\r", " ")
                                .replace("\t", " ")
                            )
                            if "  " in cleaned:
                                cleaned = " ".join(cleaned.split())
                            parts.append(cleaned)
                        elif isinstance(value, (int, float, bool)):
                            parts.append(str(value))
            elif isinstance(current, list):
                # Добавляем элементы в обратном порядке для сохранения порядка
                stack.extend(reversed(current))

        return " ".join(parts)

    @classmethod
    async def prepare_ch_repo(
        cls, app_state: State, model: ModelType
    ) -> ClickHouseRepository:
        """
        метод дублирует аналогичный метод из SearchCHService
        0. получает фабрику
        1. создает ch_repo
        2. проверяет и при необходимости создает таблицу для хранения индекса
        3. возвращает ch_repo
        """
        ch_repo_factory: ClickHouseRepositoryFactory = (
            # get_clickhouse_repository_factory(request)
            app_state.ch_repo_factory
        )

        table_name = f"{model.__tablename__}_fuzzy"
        sql_table: str = f"""
                                        CREATE TABLE IF NOT EXISTS default.{table_name}
                                        (
                                            id UInt64,
                                            search_content String,
                                            updated_at DateTime
                                        )
                                        ENGINE = ReplacingMergeTree(updated_at)
                                        ORDER BY id;
                                    """
        sql_index: str = f"""
                                        ALTER TABLE default.{table_name}
                                        ADD INDEX IF NOT EXISTS inv_text_idx(search_content) TYPE text(tokenizer =
                                       'splitByNonAlpha', preprocessor = lower(search_content));
                                      """
        ch_repo = ch_repo_factory.for_table(table_name)
        create_table = await ch_repo.create_table(sql_table, sql_index)
        return ch_repo

    @classmethod
    async def prepare_ch_repo_redis(cls, model: ModelType) -> ClickHouseRepository:
        """
        метод дублирует аналогичный метод из SearchCHService
        0. получает фабрику
        1. создает ch_repo
        2. проверяет и при необходимости создает таблицу для хранения индекса
        3. возвращает ch_repo
        """
        ch_repo_factory: ClickHouseRepositoryFactory = ch_manager.repo_factory
        table_name = f"{model.__tablename__}_fuzzy"
        sql_table: str = f"""
                                            CREATE TABLE IF NOT EXISTS default.{table_name}
                                            (
                                                id UInt64,
                                                search_content String,
                                                updated_at DateTime
                                            )
                                            ENGINE = ReplacingMergeTree(updated_at)
                                            ORDER BY id;
                                        """
        sql_index: str = f"""
                                            ALTER TABLE default.{table_name}
                                            ADD INDEX IF NOT EXISTS inv_text_idx(search_content) TYPE text(tokenizer =
                                           'splitByNonAlpha', preprocessor = lower(search_content));
                                          """
        ch_repo = ch_repo_factory.for_table(table_name)
        create_table = await ch_repo.create_table(sql_table, sql_index)
        return ch_repo
