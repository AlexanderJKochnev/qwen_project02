# app.core.repository.clickhouse_repository.py
"""
Метод	Назначение
create()	Создание одной записи
bulk_insert()	Массовая вставка (сотни/тысячи записей)
get_by_id()	Получение по ID
get_all()	Все записи с фильтрацией и пагинацией
search()	Поиск по массиву тегов
update()	Обновление (через версионирование)
soft_delete()	Мягкое удаление
soft_delete_batch()	Массовое мягкое удаление
cleanup_deleted()	Физическое удаление старых записей
cleanup_old_versions()	Очистка старых версий
"""

from typing import Any, Dict, List, Optional, Tuple
from clickhouse_connect.driver.asyncclient import AsyncClient
from pypika import (
    Table,
    Query,
    Order,
    CustomFunction,
)  # , functions as fn, CustomFunction
from loguru import logger


class ClickHouseRepository:
    """
    Универсальный асинхронный репозиторий для работы с ClickHouse.
    ОСОБЕННОСТИ - НЕ ЗАБЫВАТЬ:
    CREATE = INSERT
    UPDATE = INSERT (точно указать уникальные ключи! если предполагается и их изименение - тогда DELETE + INSERT)
    DELETE = INSERT (deleted_at=1, остальные поля оставить пустые)
    * ПОКА ЖЕСТКО ЗАШИТА ПОД ТАБЛИЦУ images_metadata (уже расшито? проверить)
    НУЖНО ОБЕСПЕЧИТЬ ЧТО БЫ В WHERE подставлялись поля из ORDER BY (это уникальные индексы по ним идентифицируется
    запись и ее версия
    проверка запроса без вставки SETTINGS dry_run = 1; дописать в конце запроса
    """

    def __init__(self, client: AsyncClient, table_name: str):
        """
        Args:
            client: ClickHouse async client
            table_name: Имя таблицы (в формате 'database.table' или просто 'table')
        """
        self.client = client
        self.table_name = table_name  # таблица для create/update/delete (можно также посмотреть/восстановить
        # удаленные записи
        if table_name == "images_metadata":
            self.select_table = f"{table_name}_active"
            self.is_deleted = "is_deleted"
            self.orderby = ["fid", "table"]
        else:
            self.select_table = self.table_name

    async def create(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Создание одной записи
        Args: data: Словарь с данными для вставки
        Returns: Вставленные данные
        """
        columns = list(data.keys())
        values = list(data.values())
        events = Table(self.table_name)
        q = Query.into(events).columns(*columns).insert(*values)
        await self.client.query(q.get_sql())
        return data

    async def create_table(self, sql_table: str, sql_index: str):
        """
        проверка существования и создания таблицы с индексом
        просто передается готовые
        1. sql запрос на создание таблицы и
        2. sql запрос на создание индекса
        пример см. app.core.service.search_service.SearchCHService.init_insert
        """
        try:
            await self.client.query(sql_table)
            result = True
        except Exception as e:
            err = f"Table creation failed: {e}."
            logger.error(err)
            result = False
        try:
            await self.client.query(sql_index)
            result = True
        except Exception as e:
            logger.warning(f"Index creation failed: {e}")
            result = False
        finally:
            return result

    async def run_ch_sql(self, sql_raw: str, **kwargs):
        """
        запуск сырых sql запросов insert/update/delete
        не возвращают ничего
        """
        try:
            await self.client.query(sql_raw)
            return True
        except Exception as e:
            logger.error(f"run_ch_sql. {e}")
            return False

    async def bulk_insert(self, datas: List[Dict[str, Any]]):
        """
        Массовая вставка записей.
        """
        try:
            fields = tuple(datas[-1].keys())
            values = [tuple(a.values()) for a in datas]
            await self.client.insert(self.table_name, values, fields)
            # events = Table(self.select_table)
            # q = Query.into(events).columns(*fields).insert(*values)
            # print(f'{q.get_sql()=}')
            # await self.client.query(q.get_sql())
        except Exception as e:
            logger.error(f"clickhouse.bulk_insert. {e}")
            raise

    async def bulk_insert2(self, datas: List[tuple], columns: List[str]) -> bool:
        """
        массовая вставка данных в таблицу
        datas: список кортежей - значения полей. порядок имеет значение
        columns: список наименования колонок - должен согласовываться с со списком datas (количество и порядок)
        метод не возвращает ничего
        """
        try:
            await self.client.insert(self.table_name, datas, columns)
            return True
        except Exception as e:
            logger.error(f" ошибка добавления данных в таблицу {self.table_name}. e")
            return False

    # ============================================================
    # READ
    # ============================================================

    async def get_ch_by_id(
        self,
        id_field: str,
        id_value: Any,
        fields: list = ["fid", "fid_thumb"],
        order_by: str = "inserted_at DESC",
    ) -> Optional[Dict[str, Any]]:
        """
        Получение записи по ID.
        Args:
            id_field: Имя поля ID
            id_value: Значение ID
        """
        try:
            events = Table(self.select_table)
            if fields:
                q = Query.from_(events).select(*(events[k] for k in fields))
            else:
                q = Query.from_(events)
            q = q.where(events[id_field] == id_value)
            if order_by:
                if "DESC" in order_by:
                    order_by = order_by.replace("DESC", "").strip()
                    q = q.orderby(events[order_by], order=Order.desc)
                else:
                    q = q.orderby(order_by)
            q = q.limit(1)
            # logger.warning(f'==={q.get_sql()}')
            result = await self.client.query(q.get_sql())
            # result = await self.client.query(query, {'id': id_value})
            return result.first_item if result.row_count > 0 else None
        except Exception as e:
            logger.error(f"records with {id_field} = {id_value} is not found. {e}")
            return None

    async def get_by_ids(
        self,
        id_field: str,
        id_values: List,
        fields: list = ["fid", "fid_thumb"],
        order_by: str = "inserted_at DESC",
    ) -> Optional[Dict[str, Any]]:
        """
        Получение записи по ID.
        """
        events = Table(self.select_table)
        if fields:
            q = Query.from_(events).select(*(events[k] for k in fields))
        else:
            q = Query.from_(events)
        q = q.where(events[id_field].isin(id_values))
        if order_by:
            if "DESC" in order_by:
                order_by = order_by.replace("DESC", "").strip()
                q = q.orderby(events[order_by], order=Order.desc)
            else:
                q = q.orderby(order_by)
        # q = q.limit(1)
        result = await self.client.query(q.get_sql())
        if result.row_count == 0:
            return {}
        # data: List[dict] = [dict(zip(result.column_names, row)) for row in result.result_rows]
        data: dict = {fid: fid_thumb for fid, fid_thumb in result.result_rows}
        return data

    async def get(
        self,
        order_by: Optional[str] = None,
        limit: int = 30,
        page: int = 1,
        fields: Tuple[str, str] | None = None,
    ) -> List[Dict[str, Any]]:
        """
        Получение всех записей с фильтрацией и пагинацией.
        """
        # events = Table(self.table_name)
        events = Table(self.select_table)
        if fields:
            q = Query.from_(events).select(*(events[k] for k in fields))
        else:
            q = Query.from_(events)
        if limit:
            q = q.limit(limit)
        if page:
            q = q.offset((page - 1) * limit)
        if order_by:
            if "DESC" in order_by:
                order_by = order_by.replace("DESC", "").strip()
                q = q.orderby(events[order_by], order=Order.desc)
            else:
                q = q.orderby(order_by)
        # print(q.get_sql())
        result = await self.client.query(q.get_sql())
        if result.row_count == 0:
            return []
        data: List[dict] = [
            dict(zip(result.column_names, row)) for row in result.result_rows
        ]
        return data

    async def get_all(
        self, order_by: Optional[str] = None, fields: list = None
    ) -> List[Dict[str, Any]]:
        """
        Получение всех записей с фильтрацией и пагинацией.
        Args:
        """
        # events = Table(self.table_name)
        events = Table(self.select_table)
        if fields:
            q = Query.from_(events).select(*(events[k] for k in fields))
        else:
            q = Query.from_(events)
        if order_by:
            if "DESC" in order_by:
                order_by = order_by.replace("DESC", "").strip()
                q = q.orderby(events[order_by], order=Order.desc)
            else:
                q = q.orderby(order_by)
        # print(q.get_sql())
        result = await self.client.query(q.get_sql())
        if result.row_count == 0:
            return []
        data: List[dict] = [
            dict(zip(result.column_names, row)) for row in result.result_rows
        ]
        return data

    async def exact_search(
        self,
        tag_value: str,
        fields: list = ["fid", "fid_thumb", "inserted_at"],
        order_by: str = "inserted_at",
    ) -> List[Dict[str, Any]]:
        """
        Search by tag
        ПЕРЕДЕЛАТЬ !!!
        """
        # Первый аргумент — имя функции в ClickHouse, второй — параметры
        has_token_func = CustomFunction("hasAllTokens", ["field", "token"])
        events = Table(self.select_table)
        if fields:
            q = Query.from_(events).select(*(events[k] for k in fields))
        else:
            q = Query.from_(events)
        q = q.where(has_token_func(events["tags"], tag_value))
        if order_by:
            if "DESC" in order_by:
                order_by = order_by.replace("DESC", "").strip()
                q = q.orderby(events[order_by], order=Order.desc)
            else:
                q = q.orderby(order_by)
        # q = q.limit(1) ищем все
        # logger.warning(f'==={q.get_sql()}')
        result = await self.client.query(q.get_sql())
        if result.row_count == 0:
            return []
        data: List[dict] = [
            dict(zip(result.column_names, row)) for row in result.result_rows
        ]
        return data
        # return result.first_item if result.row_count > 0 else None

    # ============================================================
    # UPDATE (через версионирование)
    # ============================================================

    async def update(
        self, id_field: str, id_value: Any, data: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """
        Обновление записи (создается новая версия, старая "удаляется").
        если обновляется ключевое поле (id_field) - это delete + insert
        если любые другие это insert поверх прежней записи
        Args:
            id_field: Имя поля ID
            id_value: Значение ID
            data: Новые данные

        Returns:
            Новая версия записи
        """
        if data.get(id_field) is None:
            data[id_field] = id_value
        if data.get(id_field) != id_value:
            # DELETE PREV VERSION
            table_name = data.get("table")
            try:
                events = Table(self.table_name)
                # events = Table(self.select_table)
                q = (
                    Query.into(events)
                    .columns(events[id_field], events["table"], events[self.is_deleted])
                    .insert(id_value, table_name, 1)
                )
                _ = await self.client.command(q.get_sql())
            except Exception as e:
                logger.error(f"clickhouse repository.update {e}")
                pass  # на случай если запись не существует - пропускаем ошибку и создаем новую
        result = await self.create(data)
        return result

    # ============================================================
    # DELETE (soft delete)
    # ============================================================

    async def soft_delete(self, id_field: str, id_value: Any, table_name: str) -> bool:
        """
        Мягкое удаление записи (заполняется deleted_at).
        Returns:
            True если удалили хотя бы одну запись
        """
        events = Table(self.table_name)
        # events = Table(self.select_table)

        q = (
            Query.into(events)
            .columns(events[id_field], events["table"], events[self.is_deleted])
            .insert(id_value, table_name, 1)
        )
        _ = await self.client.command(q.get_sql())
        return True  # Если нет ошибки - считаем успехом

    # ============================================================
    # ОЧИСТКА (удаление физическое) автоматически через 30 дней
    # ============================================================

    # ============================================================
    # PURE RAW SQL ЗАПРОСЫ НА ВЫБОРКУ
    # ============================================================

    async def run_raw_sql(self, raw_sql: str) -> List[dict]:
        """
        запускаем чистый  RAW SQL только на выборку со сложными условиями
        возвращает список словарей
        """
        result = await self.client.query(raw_sql)
        if result.row_count == 0:
            return []
        data: List[dict] = [
            dict(zip(result.column_names, row)) for row in result.result_rows
        ]
        return data

    async def run_raw_sql2(self, raw_sql: str) -> Optional[List[dict]]:
        """
        запускаем чистый  RAW SQL только на выборку со сложными условиями
        возвращает
        кортеж instances + total_count
        """
        result = await self.client.query(raw_sql)
        if result.row_count == 0:
            return None
        data: List[dict] = [
            dict(zip(result.column_names, row)) for row in result.result_rows
        ]
        return data

    async def run_raw_sql_with_params(self, sql: str, parameters, **kwargs):
        """
        запускаем чистый  RAW SQL только на выборку со сложными условиями и параметрами
        параметры подстfавляются на стороне clickhouse
        НЕ РАБОТАЕТ СО СЛОВАРЯМИ - нужно менять настройки и проверять на что повлияет
        """
        query_context = self.client.create_query_context(sql, parameters=parameters)
        print(query_context)
        result = await self.client.query(sql, parameters=parameters)
        return [row for row in result.result_rows]


# ============================================================
# ФАБРИКА ДЛЯ БЫСТРОГО СОЗДАНИЯ РЕПОЗИТОРИЕВ
# ============================================================


class ClickHouseRepositoryFactory:
    """Фабрика для создания репозиториев с предустановленным клиентом."""

    def __init__(self, client: AsyncClient):
        self.client = client

    def for_table(self, table_name: str) -> ClickHouseRepository:
        """Создать репозиторий для конкретной таблицы."""
        return ClickHouseRepository(self.client, table_name)


from typing import Any
from loguru import logger


class ClickHouseSchemaInitializer:
    """
    инициализация таблиц для разреженных индексов и словарей для них ПРОВЕРИТЬ И ИМПЛЕМЕНТИРОВАТЬ
    """

    def __init__(self, ch_manager: Any):
        self.ch = ch_manager

    async def _get_client(self):
        return getattr(self.ch, "_client", None) or await self.ch.connect()

    # -------------------------------------------------------------------------
    # 1. Методы для словаря токенов (default.token_vocab)
    # -------------------------------------------------------------------------
    async def ensure_vocab_table(self) -> None:
        """Создает таблицу словаря токенов, если она не существует."""
        client = await self._get_client()
        sql = """
        CREATE TABLE IF NOT EXISTS default.token_vocab
        (
            `token` String,
            `token_id` UInt32
        )
        ENGINE = MergeTree()
        ORDER BY token
        SETTINGS index_granularity = 8192;
        """
        await client.command(sql)
        logger.debug("Проверка таблицы default.token_vocab завершена")

    async def ensure_vocab_indexes(self) -> None:
        """Проверяет и при необходимости создает индексы для default.token_vocab."""
        client = await self._get_client()
        # Для словаря основной поиск идет по первичному ключу (ORDER BY token).
        # Добавляем bloom_filter только на случай поиска по подстрокам или редким проверкам,
        # но по умолчанию для точного совпадения IN (...) первичного ключа достаточно.
        check_sql = """
        SELECT count()
        FROM system.data_skipping_indices
        WHERE database = 'default'
          AND table = 'token_vocab'
          AND name = 'idx_token_bf';
        """
        exists = (await client.query(check_sql)).first_row
        if not exists or exists == 0:
            await client.command(
                "ALTER TABLE default.token_vocab ADD INDEX idx_token_bf token TYPE bloom_filter(0.01) GRANULARITY 1;"
            )
            await client.command(
                "ALTER TABLE default.token_vocab MATERIALIZE INDEX idx_token_bf SETTINGS mutations_sync = 1;"
            )
            logger.info(
                "Создан и материализован индекс idx_token_bf для default.token_vocab"
            )

    # -------------------------------------------------------------------------
    # 2. Методы для инвертированного индекса (default.{tbl_name})
    # -------------------------------------------------------------------------
    async def ensure_inverted_table(self, tbl_name: str) -> None:
        """Создает таблицу инвертированного индекса, если она не существует."""
        client = await self._get_client()
        sql = f"""
        CREATE TABLE IF NOT EXISTS default.{tbl_name}
        (
            `token_id` UInt32,
            `id` UInt64,
            `weight` Float32
        )
        ENGINE = SummingMergeTree(weight)
        ORDER BY (token_id, id)
        SETTINGS index_granularity = 8192;
        """
        await client.command(sql)
        logger.debug(f"Проверка таблицы default.{tbl_name} завершена")

    async def ensure_inverted_indexes(self, tbl_name: str) -> None:
        """
        Проверяет наличие проекции/индекса по полю id в default.{tbl_name}.
        Ускоряет поиск старых весов документа (WHERE id IN ...) при синхронизации с PostgreSQL.
        """
        client = await self._get_client()
        # Проверяем наличие проекции по id (в ClickHouse проекции хранятся в system.projections)
        check_proj_sql = f"""
        SELECT count()
        FROM system.projections
        WHERE database = 'default'
          AND table = '{tbl_name}'
          AND name = 'proj_by_id';
        """
        exists = (await client.query(check_proj_sql)).first_row
        if not exists or exists == 0:
            await client.command(f"""
                ALTER TABLE default.{tbl_name}
                ADD PROJECTION proj_by_id
                (
                    SELECT token_id, id, sum(weight)
                    GROUP BY id, token_id
                );
                """)
            await client.command(
                f"ALTER TABLE default.{tbl_name} MATERIALIZE PROJECTION proj_by_id SETTINGS mutations_sync = 1;"
            )
            logger.info(
                f"Создана и материализована проекция proj_by_id для default.{tbl_name}"
            )

    async def init_all(self, tbl_name: str) -> None:
        """Единая точка входа для инициализации схемы при старте приложения."""
        await self.ensure_vocab_table()
        await self.ensure_vocab_indexes()
        await self.ensure_inverted_table(tbl_name)
        await self.ensure_inverted_indexes(tbl_name)
