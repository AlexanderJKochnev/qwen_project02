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

import asyncio
import time
from datetime import datetime
from typing import Any, List, Tuple, Type
import numpy as np
import clickhouse_connect
from clickhouse_connect.driver import AsyncClient
from clickhouse_connect.driver.external import ExternalData
from loguru import logger
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.functions import count, func

from app.core.config.database.click_async import ch_manager
from app.core.config.database.db_async import db_manager
from app.core.config.database.sparse_client import sparse_client
from app.core.config.project_config import settings
from app.core.models.vector_tmp import Vector_tmp, VectorSparseTmp
from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
    ClickHouseRepositoryFactory,
)
from app.core.types import ModelType
from app.core.utils.common_utils import jprint
from app.core.utils.converters import get_top_5_scaled
from app.core.utils.project_config_utils import tbl_name
from app.dependencies import get_ch_client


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
            # result = await session.execute(stmt)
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
        # query_vec = await sparse_client.embed_documents(query)
        # qq = get_top_5_scaled(query_vec, 1000)
        # logger.warning(len(query_vec))
        # logger.warning(qq)
        query_vec = await sparse_client.embed_query(query)
        # logger.warning(f"{query_vec=}")
        if not query_vec:
            return []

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
        # request with ranking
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
        # request without rank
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
        result = await ch_repo.run_raw_sql_with_params(sql, parameters)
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
        return {"query": query, "query_vec": query_vec, "result": result}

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


class InvertedSparseSearch:

    @classmethod
    async def search(
        self, query: str, limit: int = 20, top_n: int | None = None
    ) -> list[dict[str, Any]]:
        if not query:
            return []

        t0 = time.perf_counter()
        client = get_ch_client()
        q_vec = await sparse_client.embed_query(query)
        # logger.info(f"q_vec")
        logger.pretty(q_vec, level="WARNING")
        # q_doc = await sparse_client.embed_documents(query)
        # logger.pretty(q_doc, title="query_doc:", level="INFO")
        t1 = time.perf_counter()

        # Берем top_n самых весомых строковых токенов прямо из вектора запроса
        top_items = sorted(q_vec.items(), key=lambda x: x[1], reverse=True)[
            : (top_n or 10)  # self.top_n)
        ]
        tokens = [t for t, _ in top_items]

        # Точечный поиск ID по первичному ключу token_vocab (занимает ~2-4 мс)
        vocab_rows = (
            await client.query(
                "SELECT token, token_id FROM default.token_vocab WHERE token IN {tokens:Array(String)}",
                parameters={"tokens": tokens},
            )
        ).result_rows

        vocab_map = {str(t): int(t_id) for t, t_id in vocab_rows}
        if not vocab_map:
            return []

        q_ids = [vocab_map[t] for t, _ in top_items if t in vocab_map]
        q_weights = [float(w) for t, w in top_items if t in vocab_map]
        t1 = time.perf_counter()

        res = await client.query(
            """
                WITH
                    {q_ids:Array(UInt32)} AS q_i,
                    {q_w:Array(Float32)} AS q_v
                SELECT
                    id,
                    sum(weight * q_v[indexOf(q_i, token_id)]) AS score
                FROM default.item_test_inverted_index
                WHERE token_id IN {q_ids:Array(UInt32)}
                GROUP BY id
                HAVING score > 0
                ORDER BY score DESC
                LIMIT {lim:UInt32}
                """,
            parameters={
                "q_ids": q_ids,
                "q_w": q_weights,
                "lim": limit,
            },
        )
        t2 = time.perf_counter()
        logger.info(
            f"Search '{query}': embed+vocab={(t1 - t0) * 1000:.1f}ms | ch_sql={(t2 - t1) * 1000:.1f}ms"
        )

        return [{"id": doc_id, "score": score} for doc_id, score in res.result_rows]

    @staticmethod
    def build_sync_queries(tbl_name: str) -> list[str]:
        """
        Возвращает список SQL-запросов для синхронизации батча из PostgreSQL в ClickHouse:
        1. Обновление словаря token_vocab (только новые токены).
        2. Вставка только изменившихся/удаленных/новых весов в inverted_index (SummingMergeTree).
        """
        pg_conn = (
            f"postgresql('{settings.PG_ALIAS}:{settings.POSTGRES_PORT}', "
            f"'{settings.POSTGRES_DB}', 'vector_sparse_tmp', "
            f"'{settings.POSTGRES_USER}', '{settings.POSTGRES_PASSWORD}')"
        )

        # Шаг 1: Добавляем новые токены в словарь token_vocab, если они появились в батче
        sql_update_vocab = f"""
        INSERT INTO default.token_vocab (token, token_id)
        WITH
            (SELECT coalesce(max(token_id), 0) FROM default.token_vocab) AS max_tid,
            incoming_tokens AS (
                SELECT DISTINCT token
                FROM {pg_conn}
                WHERE tbl = '{tbl_name}' AND token != ''
            )
        SELECT
            inc.token,
            toUInt32(max_tid + row_number() OVER (ORDER BY inc.token)) AS token_id
        FROM incoming_tokens AS inc
        LEFT ANTI JOIN default.token_vocab AS v ON inc.token = v.token;
        """

        # Шаг 2: Вычисляем дельту (new_weight - old_weight) только для изменившихся токенов
        # Общие токены с неизменным весом (delta == 0) отбрасываются и не пишутся на диск
        sql_sync_index = f"""
        INSERT INTO default.{tbl_name} (token_id, id, weight)
        WITH
            -- Все строки из временной таблицы PG для целевой таблицы
            pg_raw AS (
                SELECT
                    toUInt64(id) AS id,
                    token,
                    toFloat32(weight) AS weight
                FROM {pg_conn}
                WHERE tbl = '{tbl_name}'
            ),
            -- Список всех уникальных ID документов в текущем батче (включая удаленные, где token = '')
            batch_ids AS (
                SELECT DISTINCT id FROM pg_raw
            ),
            -- Новое состояние из PG (с переведенными token_id)
            new_state AS (
                SELECT
                    v.token_id AS token_id,
                    p.id AS id,
                    p.weight AS new_w
                FROM pg_raw AS p
                INNER JOIN default.token_vocab AS v ON p.token = v.token
                WHERE p.token != '' AND p.weight != 0
            ),
            -- Текущее состояние в ClickHouse только для документов из батча
            old_state AS (
                SELECT
                    token_id,
                    id,
                    sum(weight) AS old_w
                FROM default.{tbl_name}
                WHERE id IN (SELECT id FROM batch_ids)
                GROUP BY token_id, id
                HAVING abs(old_w) > 1e-6
            )
        SELECT
            coalesce(n.token_id, o.token_id) AS token_id,
            coalesce(n.id, o.id) AS id,
            toFloat32(coalesce(n.new_w, 0) - coalesce(o.old_w, 0)) AS delta_w
        FROM new_state AS n
        FULL OUTER JOIN old_state AS o
            ON n.token_id = o.token_id AND n.id = o.id
        WHERE abs(delta_w) > 1e-6;
        """

        return [sql_update_vocab, sql_sync_index]

    @classmethod
    async def get_tables(
        cls, session: AsyncSession, model: type[VectorSparseTmp] = VectorSparseTmp
    ) -> List[str]:
        """получение списка таблиц для которых заполнены индексы"""
        stmt = select(model.tbl).distinct()
        return (await session.scalars(stmt)).all()

    @classmethod
    async def sync_sparse_batch_to_clickhouse(cls):
        """
        перенос данных из pg в click
        """
        try:
            client = get_ch_client()
            model = VectorSparseTmp
            async with db_manager.session_maker() as session:
                tbl_names = await cls.get_tables(session, model)
                for tbl_name in tbl_names:
                    queries = cls.build_sync_queries(tbl_name)
                    for sql in queries:
                        await client.command(sql)
                    # Шаг 3: Стираем обработанные записи из временной таблицы PostgreSQL
                    await session.execute(delete(model).where(model.tbl == tbl_name))
                    await session.commit()
        except Exception as e:
            logger.error(f"sync_sparse_batch_to_clickhouse.error: {e}")
