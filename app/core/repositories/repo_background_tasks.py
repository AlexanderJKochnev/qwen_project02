# app.core.repositories.repo_backround_tasks.py
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.project_config import settings
from app.core.models.base_model import get_model_by_name
from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
    ClickHouseRepositoryFactory,
)
from app.core.repositories.search_repository import SearchCHRepository

# from app.core.repositories.sqlalchemy_repository import Repository
from app.core.types import ModelType
from app.core.utils.backgound_tasks import background_unique
from app.core.utils.fts_tokenizer import tokenized_string
from app.core.utils.hashes import FastImageHasher
from app.core.utils.headers import content_type_magic, make_meta
from app.core.utils.image_processor import ImageProcessingConfig, ImageProcessor
from app.core.utils.reindexation import (
    extract_text_optimized,
)
from app.dependencies import get_clickhouse_repository_factory
from app.service_registry import get_repo
from app.support.drink.model import Drink
from app.support.item.model import Item


class Background:
    """
    run_sync_background:            запуск фоновой синхронизации
        _get_item_drink_pairs:      Получаем ID пар ITEM_ID, DRINK_ID для обработки (индекс hash)
        _process_pairs:             Обработка пар ITEM_ID, DRINK_ID
            _load_drinks_batch:     Получение данных для чанка (словарь {drink_id: drink_dict}
            _process_chunk:         Обработка чанка
                extract_text_optimized:     Извлечение текста из словаря
                tokenized_string            Нормализация текста
            _bulk_update_items:     Сохранение результата
    """

    model: ModelType
    search_repo: SearchCHRepository()
    item_model: ModelType  # = get_model_by_name('Item') # Item  # item_repository.model
    drink_model: ModelType  # = get_model_by_name('Drink')  # drink_repository.model
    item_repository = None  # = get_repo(item_model.__name__)  # ItemRepository
    drink_repository = None  # = get_repo(drink_model.__name__)  # DrinkRepository
    ch_repo: ClickHouseRepository = None

    @classmethod
    def get_item_drink(cls, id: int):
        # переопределеяемый метод, для получения списка ids of Item отфильтрованного по id в связанной таблице
        # если не значит см ниже
        return select(None, None)

    @classmethod
    @background_unique
    async def run_sync_background(
        cls,
        request: Request,
        start_model,
        start_id: int,
        path_str: str,
        session_factory,
        skip_keys: set,
    ):
        """Точка входа для фоновой синхронизации поля search_content
        если start_model = None: полная реиндексация
        СЮДА ВРЕЗАТЬ ВСЕ ЧТО ЗАВИСИТ ОТ ПОЛЯ

        skip_keys: список полей не участвующих в индексе
        """
        if start_model:
            task_name = f"{start_model.__name__}_{start_id}"
        else:
            task_name = "full_reindexation"
        logger.info(f"🚀 Начало фоновой синхронизации: {task_name}")
        cls.search_repo = SearchCHRepository()
        cls.item_model: ModelType = get_model_by_name(
            "Item"
        )  # Item  # item_repository.model
        cls.drink_model: ModelType = get_model_by_name(
            "Drink"
        )  # drink_repository.model
        cls.item_repository = get_repo(cls.item_model.__name__)  # ItemRepository
        cls.drink_repository = get_repo(cls.drink_model.__name__)  # DrinkRepository
        cls.ch_repo = await cls.prepare_ch_repo(request, cls.item_model)
        async with session_factory() as session:
            try:
                # Получаем ID пар для обработки.
                pairs = await cls._get_item_drink_pairs(
                    session, start_model, start_id, path_str
                )

                if not pairs:
                    logger.warning(f"⚠️ Нет данных для синхронизации: {task_name}")
                    return

                logger.info(f"📊 Найдено {len(pairs)} записей для обработки")
                # Обрабатываем с прогресс-баром
                updated_count = await cls._process_pairs(
                    request, session, pairs, skip_keys
                )

                await session.commit()
                logger.success(
                    f"✅ Синхронизация завершена: {task_name}, обновлено {updated_count} записей"
                )

            except Exception as e:
                await session.rollback()
                logger.error(f"❌ Ошибка синхронизации {task_name}: {e}")
                raise

    @classmethod
    async def _get_item_drink_pairs(
        cls, session: AsyncSession, current_model, start_id: int, path_str: str
    ) -> list:
        """
        Возвращает список пар [(item_id, drink_id), ...]
        если current_model == None - полная переиндексация
        """

        try:
            # Строим запрос
            if current_model:
                stmt = cls.get_item_drink(start_id)
                logger.debug(
                    f"🔍 Выполнение запроса для {current_model.__name__}.{start_id}"
                )
            else:
                logger.warning("full reindexation")
                stmt = select(cls.item_model.id, cls.item_model.drink_id).where(
                    cls.item_model.drink_id.isnot(None)
                )
            result = await session.execute(stmt)
            pairs = [(item_id, drink_id) for item_id, drink_id in result.all()]
            logger.debug(f"📋 Получено {len(pairs)} пар Item-Drink")
            return pairs

        except Exception as e:
            logger.error(f"Ошибка получения пар: {e}")
            raise

    @staticmethod
    def _find_relationship(mapper, part_name: str) -> Optional[str]:
        """Ищет relationship по имени"""
        part_lower = part_name.lower()
        for rel in mapper.relationships:
            if rel.mapper.class_.__name__.lower() == part_lower:
                return rel.key
        return None

    @classmethod
    async def _process_pairs(
        cls, request: Request, session: AsyncSession, pairs: list, skip_keys: set
    ) -> int:
        """
        _process_pairs
        _load_drinks_batch
        _process_chunk
        _bulk_update_items
        Обрабатывает пары (item_id, drink_id) с логированием прогресса
        pairs = [(item_id, drink_id), ...]

        skip_keys: список полей не участвующих в индексе
        """
        chunk_size = 1500
        total = len(pairs)
        updated_count = 0

        logger.info(f"🔄 Начало обработки {total} записей")

        # Логируем прогресс каждые 5%
        next_log_percent = 5
        start_time = asyncio.get_event_loop().time()

        for i in range(0, total, chunk_size):
            chunk = pairs[i : i + chunk_size]

            # Получаем Drink данные для чанка
            drinks: Dict[Any, dict] = await cls._load_drinks_batch(session, chunk)
            # {drink_id: drink_dict}
            # Обрабатываем чанк
            chunk_updates: list = cls._process_chunk(chunk, drinks, skip_keys)

            # Сохраняем результаты
            if chunk_updates:
                await cls.item_repository.bulk_update(chunk_updates, session)
                updated_count += len(chunk_updates)
                ids = [a for a, b in chunk_updates]
                # обновление в clickhouse
                ch_count = await cls.search_repo.update_insert(
                    cls.ch_repo, session, ids
                )
            # Логируем прогресс
            current_percent = (updated_count / total) * 100
            if current_percent >= next_log_percent:
                elapsed = asyncio.get_event_loop().time() - start_time
                speed = updated_count / elapsed if elapsed > 0 else 0
                logger.info(
                    f"📈 Прогресс: {current_percent:.1f}% "
                    f"({updated_count}/{total}) "
                    f"скорость: {speed:.0f} зап/сек"
                )
                next_log_percent += 5

            # Даем время другим задачам
            await asyncio.sleep(0.01)
        # Финальный лог
        elapsed = asyncio.get_event_loop().time() - start_time
        logger.success(
            f"✅ Обработка завершена: {updated_count} записей за {elapsed:.1f} сек, "
            f"средняя скорость: {updated_count / elapsed:.0f} зап/сек"
        )

        return updated_count

    @classmethod
    async def _load_drinks_batch(
        cls, session: AsyncSession, chunk: list
    ) -> Dict[Any, Dict]:
        """
        Загружает Drink данные для чанка пар
        Возвращает словарь {drink_id: drink_dict}
        """

        # Получаем уникальные drink_id
        drink_ids = list(set([drink_id for _, drink_id in chunk]))
        stmt = cls.drink_repository.get_query()
        # Загружаем Drink объекты
        stmt = stmt.where(cls.drink_model.id.in_(drink_ids))
        result = await session.execute(stmt)

        # Превращаем в словари (unique - только уникальные)
        drinks = {drink.id: drink.to_dict_fast() for drink in result.unique().scalars()}
        # drinks = {drink.id: drink.to_dict_fast() for drink in result.scalars()}
        logger.debug(f"📦 Загружено {len(drinks)} Drink записей")
        return drinks

    @classmethod
    def _process_chunk(cls, chunk: list, drinks: dict, skip_keys: set) -> List[dict]:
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
                # content = extract_text_ultra_fast(drink_dict, skip_keys)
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
    async def _bulk_update_items(cls, session: AsyncSession, updates: list):
        """Массовое обновление Item полей"""
        if not updates:
            return

        # Получаем все Item одним запросом
        item_ids = [u["id"] for u in updates]
        stmt = select(cls.item_model).where(cls.item_model.id.in_(item_ids))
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
    async def prepare_ch_repo(cls, request: Request, model: ModelType):
        """
        метод дублирует аналогичный метод из SearchCHService
        0. получает фабрику
        1. создает ch_repo
        2. проверяет и при необходимости создает таблицу для хранения индекса
        3. возвращает ch_repo
        """
        ch_repo_factory: ClickHouseRepositoryFactory = (
            get_clickhouse_repository_factory(request)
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

    # another background task
    @classmethod
    @background_unique
    async def run_mongo_to_seaweed(
        cls,
        repository,
        model,
        image_service,  # : ThumbnailImageService,
        click_repo: ClickHouseRepository,
        fs,
        session_factory,
    ):
        """
        запуск переноса изображений из mongodb в seaweed)
        одноразовое не используется оставлено для примера
        """
        task_name = "import_mongo_to_seaweed"
        logger.info(f"🚀 Начало фоновой синхронизации: {task_name}")
        contents: list = []
        ids: list = []
        tags: list = []
        hashes: list = []
        updates: list = []  # List[Dict[id:int, seaweed_fids: []]
        click_meta: list = []  # list of tuple meta
        config_fast = ImageProcessingConfig(**settings.imageprocessing_config)
        processor_fast = ImageProcessor(config_fast)

        async def image_processing():
            nonlocal contents
            nonlocal ids
            nonlocal tags
            nonlocal hashes
            # nonlocal updates
            # nonlocal click_meta
            result = await processor_fast.process_batch(contents, remove_bg=True)
            for id, content, tag, shash, (full_data, thumb_data, _) in zip(
                ids, contents, tags, hashes, result
            ):
                if len(content) <= 150000:
                    full_data = content
                # 1. load to seawweed
                fid = await fs.upload(full_data)
                fid_thumb = await fs.upload(thumb_data)
                mime_type, _, _ = content_type_magic(full_data)
                meta_data = make_meta(
                    fid,
                    fid_thumb,
                    full_data,
                    thumb_data,
                    tag,
                    shash,
                    "items",
                    mime_type,
                )
                click_meta.append(meta_data)
                logger.warning(
                    f"{id}, {meta_data.get('mime_type')}, {meta_data.get('size_bytes')},"
                    f" {meta_data.get('thumb_size_bytes')}"
                )
                updates.append({"id": id, "seaweed_fids": (fid, fid_thumb)})

            ids, tags, result, contents, hashes = [], [], [], [], []

        async def get_item_drink():
            async with session_factory() as session:
                response = await repository.get_item_drink(session)
                if not response:
                    logger.warning(f"⚠️ Нет данных для синхронизации: {task_name}")
                else:
                    logger.info(f"📊 Найдено {len(response)} записей для обработки")
                return response

        async def update_item_drink():
            async with session_factory() as session:
                for row in updates:
                    stmt = (
                        update(model)
                        .where(model.id == row.get("id"))
                        .values(seaweed_fids=row.get("seaweed_fids"))
                    )
                    await session.execute(stmt)
                await session.commit()
                logger.info(f"📊 Обновлено {len(response)} записей в postgesql")
                return response

        response = await get_item_drink()
        if not response:
            return
        try:
            source_data = [(a.id, a.image_id, a.concat) for a in response]

            for id, image_id, tag in source_data:
                content: bytes = await image_service.get_full_image(image_id)
                source_hash = FastImageHasher.xxhash64(content)
                fid_thumb: tuple = await cls.hash_exists(source_hash, click_repo)
                if fid_thumb:
                    # message is available (defined by orinal image hash) - добавляем в items
                    updates.append({"id": id, "seaweed_fids": fid_thumb})
                    logger.warning(f"hash found! {id}: {fid_thumb}")
                    continue
                hashes.append(source_hash)
                contents.append(content)
                ids.append(id)
                tags.append(tag)
                if len(contents) >= 20:
                    await image_processing()
            if ids:
                logger.warning(f"tail of cycle is {len(ids)}")
                await image_processing()
            # add to clickhouse
            if click_meta:
                await click_repo.bulk_insert(click_meta)
            # update postgresql
            await update_item_drink()
            # await session.commit()
            logger.success(
                f"✅ Синхронизация завершена: {task_name}, обновлено записей"
            )
        except Exception as e:
            logger.error(f"❌ Ошибка синхронизации {task_name}: {e}")
            # await session.rollback()
            raise

    @classmethod
    async def hash_exists(
        cls, source_hash: int, click_repo: ClickHouseRepository
    ) -> tuple | None:
        """
        проверка - существует ли уже изображение если до возвращает fis fid_thumb
        """
        res: dict = await click_repo.get_by_id(
            "data_hash", source_hash, ["fid", "fid_thumb", "tags"]
        )
        if (
            res
        ):  # изображение с этим хэшем уже есть - просто возвращаем его без создания нового
            fid, fid_thumb, tags = res.values()
            return fid, fid_thumb
        return None
