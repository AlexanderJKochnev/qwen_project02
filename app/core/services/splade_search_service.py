# app.core.service.splade_search_service.py
"""
создание разреженного индеса в clickhouse
поиск по нему
срециальный репозиторий не требуется
для postgresql: sqlalchemy_repository
    async with db_manager.session_maker() as session: (как правило длинные запросы поэтому слвя сессия)
для clickhouse: ClickHouseRepository/ClickHouseRepositoryFactory
    ch_repo: ClickHouseRepository = await cls.init_ch_repo(tbl)
"""

from typing import List, Type

from loguru import logger
from sqlalchemy import delete, select, update

from app.core.config.database.click_async import ch_manager
from app.core.config.database.db_async import db_manager
from app.core.config.database.sparse_client import sparse_client
from app.core.config.project_config import settings
from app.core.models.vector_tmp import Vector_tmp
from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
    ClickHouseRepositoryFactory,
)
from app.core.types import ModelType
from app.core.utils.converters import get_top_5_scaled
from app.core.utils.project_config_utils import tbl_name


class SpladeCHService:
    """
    сервис для поиска по splade индексу
    0. проверка наличия таблицы
    """

    model: Type[ModelType]
    vector_tmp = Vector_tmp

    @staticmethod
    def sync_string(table_name: str):
        """
        скрипт прямого копирования из postgresql в clickhouse
        """
        PG_ALIAS = settings.PG_ALIAS
        POSTGRES_PORT = settings.POSTGRES_PORT
        POSTGRES_DB = settings.POSTGRES_DB
        POSTGRES_PASSWORD = settings.POSTGRES_PASSWORD
        POSTGRES_USER = settings.POSTGRES_USER
        VECTOR_STATUS = "c"
        return f"""
        INSERT INTO default.{table_name} (id, vec, updated_at)
SELECT
    id,
    JSONExtract(
    assumeNotNull(sparse_vec),
    'Map(String, Float32)'
    ) AS vec,
    now() AS updated_at
FROM postgresql(
    '{PG_ALIAS}:{POSTGRES_PORT}',
    '{POSTGRES_DB}',
    'vector_tmp',
    '{POSTGRES_USER}',
    '{POSTGRES_PASSWORD}'
)
WHERE sparse_vec IS NOT NULL AND
tbl = '{table_name}' AND vector_status = '{VECTOR_STATUS}';
        """

    @staticmethod
    def search_string():
        """
        скритп для поискового запроса
        """
        return """
WITH
    -- Эмбеддинг запроса, полученный через sparse_client.embed_query()
    {query_vec:Map(String, Float32)} AS q_vec,
    -- Топ-N токенов запроса для активации индекса
    {top_tokens:Array(String)} AS t_tokens
SELECT
    id,
    arraySum(
        k -> vec[k] * q_vec[k],
        arrayIntersect(mapKeys(vec), mapKeys(q_vec))
    ) AS score
FROM default.your_table_name
WHERE hasAnyTokens(mapKeys(vec), t_tokens)
ORDER BY score DESC
LIMIT 20;
        """

    @classmethod
    async def init_ch_repo(cls, table_name: str, **kwargs):
        """
        инициализация ch_repository под table_name
        """
        # Извлекаем фабрику, созданную в текущем процессе (FastAPI или ARQ)
        ch_repo_factory: ClickHouseRepositoryFactory = ch_manager.repo_factory
        if ch_repo_factory is None:
            raise RuntimeError(
                "ClickHouse пулы или фабрика репозиториев не инициализированы!"
            )

        sql_table = f"""
CREATE TABLE IF NOT EXISTS default.{table_name}
(
    id UInt64,
    vec Map(LowCardinality(String), Float32),
    updated_at DateTime
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY id;
            """
        sql_index = f"""
ALTER TABLE default.{table_name}
ADD INDEX IF NOT EXISTS idx_tokens_{table_name} mapKeys(vec) TYPE text(tokenizer = 'array')
GRANULARITY 2;
            """
        ch_repo = ch_repo_factory.for_table(table_name)
        await ch_repo.create_table(sql_table, sql_index)
        return ch_repo

    @classmethod
    async def async_with_clickhouse(cls) -> int:
        """
        синхронизация sparse индекса postgresql -> clickhouse
        берет подготовденные данные из vector_tmp
        копирует в clickhouse
        удаляет данные из vector_tmp
        (замена vector_status защищает от непреднамаренного удаления не скопированных данных)
        возвращает кол-во синхронизированных записей
        """
        model: Type[ModelType] = Vector_tmp
        # получение списка таблиц для которых заполнены индексы
        async with db_manager.session_maker() as session:
            # получение имен таблиц индексов в click
            stmt = (
                select(model.tbl)
                .distinct()
                .where(
                    Vector_tmp.sparse_vec.is_not(None), Vector_tmp.vector_status == "p"
                )
            )
            result = await session.execute(stmt)
            tbls: List[str] = (await session.scalars(stmt)).all()
            if not tbls:
                logger.info("There is no data for synchronization")
                return 0
            # фиксируем набор записей для переноса
            stmt = (
                update(model)
                .where(
                    model.sparse_vec.is_not(None),
                    model.vector_status == "p",
                )
                .values(vector_status="c")
            )
            await session.execute(stmt)
            await session.commit()

        # проверка и создание таблиц и индексов если отсутствуют
        success_tbl: list = []
        for tbl in tbls:
            # проверка наличия / создание таблицы
            ch_repo: ClickHouseRepository = await cls.init_ch_repo(tbl)
            sql_raw = cls.sync_string(tbl)
            # перекачивание данных
            result = await ch_repo.run_ch_sql(sql_raw)
            if result:
                success_tbl.append(tbl)
                logger.info(f"data for {tbl} is added to index successefull")
            else:
                logger.error(f"data for {tbl} is not added to index")
        # очистка данных
        if success_tbl:
            async with db_manager.session_maker() as session:
                stmt = delete(model).where(
                    model.sparse_vec.is_not(None),
                    model.vector_status == "c",
                )
                result = await session.execute(stmt)
                await session.commit()
                return result.rowcount
        return 0

    @classmethod
    async def splade_search_ids(
        cls,
        query: str,  # поиской запрос
        limit: int = 20,  # лимит вывода
        top_n_tokens: int = 8,
        min_token_weight: float = 0.5,
    ) -> list[int]:
        """
        Поиск ID документов по текстовому запросу.

        1. Кодирует запрос через sparse-энкодер.
        2. Отбирает топ-N токенов для активации индекса.
        3. Выполняет ранжирующий SQL в ClickHouse.
        """
        # 1. Кодируем запрос (та же очистка и модель, что и для документов)
        query_vec = await sparse_client.embed_documents(query)
        qq = get_top_5_scaled(query_vec, 1000)
        logger.warning(len(query_vec[0]))
        logger.warning(qq)
        query_vec = await sparse_client.embed_query(query)
        logger.warning(f"{query_vec=}")
        if not query_vec:
            return [query_vec]

        # 2. Отбираем самые весомые токены для индекса
        #    (чтобы hasAnyTokens не срабатывал на слишком частые/слабые токены)
        sorted_tokens = sorted(query_vec.items(), key=lambda x: x[1], reverse=True)
        top_tokens = [tok for tok, w in sorted_tokens if w >= min_token_weight][
            :top_n_tokens
        ]

        if not top_tokens:
            # Если нет токенов выше порога — используем хотя бы один самый сильный
            top_tokens = [sorted_tokens[0][0]] if sorted_tokens else []

        if not top_tokens:
            return []
        tbl: str = tbl_name(cls.model)
        # 3. SQL-запрос (параметры передаются через плейсхолдеры)
        query_vec_literal = cls.format_map_literal(query_vec)
        top_tokens_literal = "[" + ", ".join(f"'{t}'" for t in top_tokens) + "]"
        sql = f"""
        SELECT id
        FROM default.{tbl}
        WHERE hasAnyTokens(mapKeys(vec), {top_tokens_literal})
        ORDER BY arraySum(
            k -> vec[k] * {query_vec_literal}[k],
            arrayIntersect(mapKeys(vec), mapKeys({query_vec_literal}))
        ) DESC
        LIMIT {limit}
        """
        logger.warning(sql)
        sql2 = """
        SELECT id
        FROM default.{tbl}
        WHERE hasAnyTokens(mapKeys(vec), {top_tokens:Array(String)})
        ORDER BY arraySum(
            k -> vec[k] * {query_vec:Map(String, Float32)}[k],
            arrayIntersect(mapKeys(vec), mapKeys({query_vec:Map(String, Float32)}))
        ) DESC
        LIMIT {limit:UInt32}
        """
        sql = f"""
            SELECT id,
            -- колонки ниже для отладки
            -- Итоговый скор (dot product по общим токенам)
    arraySum(
        k -> vec[k] * {{query_vec:Map(String, Float32)}}[k],
        arrayIntersect(mapKeys(vec), mapKeys({{query_vec:Map(String, Float32)}}))
    ) AS score,
    -- Сколько токенов запроса вообще есть в документе
    length(arrayIntersect(mapKeys(vec), mapKeys({{query_vec:Map(String, Float32)}}))) AS shared_tokens,
    -- Сколько токенов в документе и в запросе (для контекста)
    length(mapKeys(vec)) AS doc_tokens,
    length(mapKeys({{query_vec:Map(String, Float32)}})) AS query_tokens,
    -- Сами пересекающиеся токены (для детального разбора)
    arrayIntersect(mapKeys(vec), mapKeys({{query_vec:Map(String, Float32)}})) AS common_tokens,
    -- Вклады каждого общего токена: token -> (weight_in_doc * weight_in_query)
    arrayMap(
        k -> (k, vec[k] * {{query_vec:Map(String, Float32)}}[k]),
        arrayIntersect(mapKeys(vec), mapKeys({{query_vec:Map(String, Float32)}}))
    ) AS token_contributions
            FROM default.{tbl}
            WHERE hasAnyTokens(mapKeys(vec), {{top_tokens:Array(String)}})
            ORDER BY arraySum(
                k -> vec[k] * {{query_vec:Map(String, Float32)}}[k],
                arrayIntersect(mapKeys(vec), mapKeys({{query_vec:Map(String, Float32)}}))
            ) DESC
            LIMIT {{limit:UInt32}}
        """
        sql2 = f"""
                SELECT id,
                -- колонки ниже для отладки
                -- Итоговый скор (dot product по общим токенам)
        arraySum(
            k -> vec[k] * {{query_vec:Map(String, Float32)}}[k],
            arrayIntersect(mapKeys(vec), mapKeys({{query_vec:Map(String, Float32)}}))
        ) AS score,
        -- Сколько токенов запроса вообще есть в документе
        length(arrayIntersect(mapKeys(vec), mapKeys({{query_vec:Map(String, Float32)}}))) AS shared_tokens,
        -- Сколько токенов в документе и в запросе (для контекста)
        length(mapKeys(vec)) AS doc_tokens,
        length(mapKeys({{query_vec:Map(String, Float32)}})) AS query_tokens,
        -- Сами пересекающиеся токены (для детального разбора)
        arrayIntersect(mapKeys(vec), mapKeys({{query_vec:Map(String, Float32)}})) AS common_tokens,
        -- Вклады каждого общего токена: token -> (weight_in_doc * weight_in_query)
        arrayMap(
            k -> (k, vec[k] * {{query_vec:Map(String, Float32)}}[k]),
            arrayIntersect(mapKeys(vec), mapKeys({{query_vec:Map(String, Float32)}}))
        ) AS token_contributions
                FROM default.{tbl}
                WHERE hasAnyTokens(mapKeys(vec), {{top_tokens:Array(String)}})
                LIMIT {{limit:UInt32}}
            """
        explain_sql = f"""
            EXPLAIN indexes = 1
            SELECT
                id,
                arraySum(
                    k -> vec[k] * {{query_vec:Map(String, Float32)}}[k],
                    arrayIntersect(mapKeys(vec), mapKeys({{query_vec:Map(String, Float32)}}))
                ) AS score
            FROM default.{tbl}
            WHERE hasAnyTokens(mapKeys(vec), {{top_tokens:Array(String)}})
            ORDER BY score DESC
            LIMIT {{limit:UInt32}}
        """
        parameters = {
            "tbl": tbl,
            "query_vec": query_vec,
            "top_tokens": top_tokens,
            "limit": limit,
        }
        ch_repo: ClickHouseRepository = await cls.init_ch_repo(tbl)
        # result = await ch_repo.run_raw_sql(sql)
        result = await ch_repo.run_raw_sql_with_params(sql2, parameters)
        # Выполнение (пример для clickhouse-connect)
        # result = await ch_client.query(
        #     sql,
        #     parameters={
        #         "query_vec": query_vec,
        #         "top_tokens": top_tokens,
        #         "limit": limit,
        #     }
        # )
        # return [row[0] for row in result.result_rows]

        # Заглушка для примера:
        logger.info(result)
        return {"query": query, "query_vec": query_vec, "resutl": result}

    @staticmethod
    def format_map_literal(d: dict[str, float]) -> str:
        """Преобразует Python-словарь в литерал Map, понятный ClickHouse."""
        items = []
        for k, v in d.items():
            # Экранируем одинарные кавычки в ключе
            key = k.replace("'", "\\'")
            items.append(f"'{key}': {v}")
        return "{" + ", ".join(items) + "}"

    def format_map_as_function(d: dict[str, float]) -> str:
        args = []
        for k, v in d.items():
            key = k.replace("'", "\\'")
            args.append(f"'{key}', {v}")
        return f"map({', '.join(args)})"
