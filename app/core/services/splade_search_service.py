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
from typing import Any, List, Type
import numpy as np
import clickhouse_connect
from clickhouse_connect.driver import AsyncClient
from clickhouse_connect.driver.external import ExternalData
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


class AsyncSparseVectorStore:
    def __init__(
        self,
        client: Any,
        sparse_client: Any,
        stop_ratio: float = 0.25,
        top_n: int = 5,
    ):
        self.embedder = sparse_client
        self.stop_ratio = stop_ratio
        self.top_n = top_n
        self.vocab: dict[str, int] = {}
        self.stop_ids: set[int] = set()
        self.max_id = 0
        self._lock = asyncio.Lock()

    async def _client(self):
        client = get_ch_client()
        if not self.vocab:
            async with self._lock:
                if not self.vocab:
                    rows = (
                        await client.query(
                            "SELECT token, token_id FROM default.token_vocab"
                        )
                    ).result_rows
                    self.vocab = {str(t): int(i) for t, i in rows}
                    self.max_id = max(self.vocab.values(), default=0)
                    row = (
                        await client.query(
                            "SELECT sum(total_docs) FROM default.doc_counter"
                        )
                    ).first_row
                    total = int(row[0]) if row and row[0] else 1
                    stats = await client.query(
                        "SELECT token_id FROM default.token_stats FINAL WHERE doc_freq >= {t:Int64}",
                        parameters={"t": int(total * self.stop_ratio)},
                    )
                    self.stop_ids = {int(r[0]) for r in stats.result_rows}
                    logger.info(
                        f"Vocab loaded: {len(self.vocab)} tokens, stop_ids: {len(self.stop_ids)}"
                    )
        return client

    async def upsert_documents(self, docs: list[dict[str, Any]]):
        if not docs:
            return
        client = await self._client()
        old = await client.query(
            "SELECT id, token_ids, weights, updated_at FROM default.item_test_fast FINAL WHERE id IN {ids:Array(UInt64)} AND length(token_ids) > 0",
            parameters={"ids": [int(d["id"]) for d in docs]},
        )
        rows = [[r, r, r, r, -1] for r in old.result_rows]

        async with self._lock:
            new_tokens = {
                t for d in docs for t in d.get("vec", {}) if t not in self.vocab
            }
            if new_tokens:
                vocab_rows = []
                for t in new_tokens:
                    self.max_id += 1
                    self.vocab[t] = self.max_id
                    vocab_rows.append([t, self.max_id])
                await client.insert(
                    "default.token_vocab",
                    vocab_rows,
                    column_names=["token", "token_id"],
                )

        for d in docs:
            pairs = sorted(
                (self.vocab[t], float(w)) for t, w in d.get("vec", {}).items()
            )
            rows.append(
                [
                    int(d["id"]),
                    [p for p in pairs],
                    [p for p in pairs],
                    d.get("updated_at", datetime.now()),
                    1,
                ]
            )

        await client.insert(
            "default.item_test_fast",
            rows,
            column_names=["id", "token_ids", "weights", "updated_at", "sign"],
        )

    async def search(
        self, query: str, limit: int = 20, top_n: int | None = None
    ) -> list[dict[str, Any]]:
        if not query:
            return []
        t0 = time.perf_counter()
        client = await self._client()
        t1 = time.perf_counter()
        q_vec = await self.embedder.embed_query(query)
        t2 = time.perf_counter()
        logger.warning(f"{q_vec=}")
        valid = [(self.vocab[t], float(w)) for t, w in q_vec.items() if t in self.vocab]
        if not valid:
            return []
        # ------------------------
        informative = [x for x in valid if x not in self.stop_ids]
        is_all_frequent = len(informative) == 0

        candidates = sorted(informative or valid, key=lambda x: x, reverse=True)
        top_ids = [t_id for t_id, _ in candidates[: (top_n or self.top_n)]]
        filter_func = "hasAll" if is_all_frequent else "hasAny"

        q_ids = [t_id for t_id, _ in valid]
        q_weights = [w for _, w in valid]

        res = await client.query(
            f"""
            SELECT
                id,
                arraySum(
                    (t_id, w) -> w * {{q_w:Array(Float32)}}[indexOf({{q_ids:Array(UInt32)}}, t_id)],
                    token_ids,
                    weights
                ) AS score
            FROM default.item_test_fast
            PREWHERE {filter_func}(token_ids, {{top:Array(UInt32)}})
            ORDER BY score DESC, updated_at DESC
            LIMIT 1 BY id
            LIMIT {{lim:UInt32}}
            """,
            parameters={
                "q_ids": q_ids,
                "q_w": q_weights,
                "top": top_ids,
                "lim": limit,
            },
        )
        t3 = time.perf_counter()
        logger.info(
            f"Timing: init={(t1-t0)*1000:.1f}ms | embed={(t2-t1)*1000:.1f}ms | ch_sql={(t3-t2)*1000:.1f}ms"
        )
        return [{"id": doc_id, "score": score} for doc_id, score in res.result_rows]
        # ------------------------
        informative = [x for x in valid if x not in self.stop_ids]
        candidates = sorted(informative or valid, key=lambda x: x, reverse=True)
        top_ids = [t_id for t_id, _ in candidates[: (top_n or self.top_n)]]

        q_dense = np.zeros(self.max_id + 1, dtype=np.float32)
        for t_id, w in valid:
            q_dense[t_id] = w

        res = await client.query(
            """
            WITH (SELECT groupArray(w) FROM q_vec) AS q_arr
            SELECT id, arraySum((t_id, w) -> w * q_arr[t_id + 1], token_ids, weights) AS score
            FROM default.item_test_fast FINAL
            WHERE length(token_ids) > 0 AND hasAny(token_ids, {top:Array(UInt32)})
            ORDER BY score DESC LIMIT {lim:UInt32}
            """,
            parameters={"top": top_ids, "lim": limit},
            external_data=ExternalData(
                file_name="q_vec",
                structure=["w Float32"],
                data=q_dense.tobytes(),
                fmt="RowBinary",
            ),
        )
        t3 = time.perf_counter()
        logger.info(
            f"Timing: init={(t1-t0)*1000:.1f}ms | embed={(t2-t1)*1000:.1f}ms | ch_sql={(t3-t2)*1000:.1f}ms"
        )
        return [{"id": doc_id, "score": score} for doc_id, score in res.result_rows]


class InvertedSparseSearch:
    def __init__(self, ch_manager: Any, sparse_client: Any, top_n: int = 10):
        self.ch = ch_manager
        self.embedder = sparse_client
        self.top_n = top_n
        self.vocab: dict[str, int] = {}
        self._lock = asyncio.Lock()

    async def _get_client(self):
        client = get_ch_client()
        if not self.vocab:
            async with self._lock:
                if not self.vocab:
                    rows = (
                        await client.query(
                            "SELECT token, token_id FROM default.token_vocab"
                        )
                    ).result_rows
                    self.vocab = {str(token): int(t_id) for token, t_id in rows}
                    logger.info(f"Vocab loaded: {len(self.vocab)} tokens")
        return client

    async def search(
        self, query: str, limit: int = 20, top_n: int | None = None
    ) -> list[dict[str, Any]]:
        if not query:
            return []

        t0 = time.perf_counter()
        client = await self._get_client()
        q_vec = await self.embedder.embed_query(query)
        t1 = time.perf_counter()

        # Берем top_n самых весомых строковых токенов прямо из вектора запроса
        top_items = sorted(q_vec.items(), key=lambda x: x[1], reverse=True)[
            : (top_n or self.top_n)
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
