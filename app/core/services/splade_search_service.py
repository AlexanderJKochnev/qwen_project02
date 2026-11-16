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

from datetime import datetime
from typing import List, Type
import numpy as np
import clickhouse_connect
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


import asyncio
from datetime import datetime
from typing import Any
import numpy as np
import clickhouse_connect
from clickhouse_connect.driver.asyncclient import AsyncClient
from clickhouse_connect.driver.external import ExternalData


class AsyncSparseVectorStore:
    def __init__(
        self,
        client: AsyncClient,
        table_name: str = "default.item_test_fast",
        vocab_table: str = "default.token_vocab",
        stats_table: str = "default.token_stats",
        counter_table: str = "default.doc_counter",
        stop_doc_ratio: float = 0.25,
        default_top_n: int = 5,
    ):
        self.client = client
        self.table_name = table_name
        self.vocab_table = vocab_table
        self.stats_table = stats_table
        self.counter_table = counter_table
        self.stop_doc_ratio = stop_doc_ratio
        self.default_top_n = default_top_n

        self.vocab: dict[str, int] = {}
        self.id_to_token: dict[int, str] = {}
        self.stop_token_ids: set[int] = set()
        self.max_id: int = 0
        self._vocab_lock = asyncio.Lock()

    async def initialize(self):
        """Асинхронная загрузка словаря и актуальной статистики при старте."""
        await self.reload_vocab_and_stats()

    async def reload_vocab_and_stats(self):
        """Загружает словарь и частоты токенов, обновленные триггерами ClickHouse."""
        async with self._vocab_lock:
            res = await self.client.query(
                f"SELECT token, token_id FROM {self.vocab_table}"
            )
            self.vocab = {row[0]: int(row[1]) for row in res.result_rows}
            self.id_to_token = {int(row[1]): row[0] for row in res.result_rows}
            self.max_id = max(self.vocab.values(), default=0)

            cnt_res = await self.client.query(
                f"SELECT sum(total_docs) FROM {self.counter_table}"
            )
            raw_total = cnt_res.result_rows[0][0] if cnt_res.result_rows else 0
            total_docs = max(int(raw_total or 0), 1)
            threshold = int(total_docs * self.stop_doc_ratio)

            stats_res = await self.client.query(
                f"SELECT token_id FROM {self.stats_table} FINAL WHERE doc_freq >= {{thresh:Int64}}",
                parameters={"thresh": threshold},
            )
            self.stop_token_ids = {int(row[0]) for row in stats_res.result_rows}

    async def _register_new_tokens(self, tokens: set[str]):
        """Потокобезопасная регистрация новых токенов в ClickHouse и локальном кэше."""
        async with self._vocab_lock:
            new_tokens = [t for t in tokens if t not in self.vocab]
            if not new_tokens:
                return

            rows = []
            for t in new_tokens:
                self.max_id += 1
                self.vocab[t] = self.max_id
                self.id_to_token[self.max_id] = t
                rows.append([t, self.max_id])

            await self.client.insert(
                self.vocab_table,
                rows,
                column_names=["token", "token_id"],
            )

    async def upsert_documents(self, docs: list[dict[str, Any]]):
        """
        Асинхронная вставка, обновление или мягкое удаление (если vec пустой).
        Триггеры Materialized View в ClickHouse автоматически пересчитают частоты.
        """
        if not docs:
            return

        doc_ids = [int(doc["id"]) for doc in docs]

        # 1. Выбираем старые версии только для переданных id с FINAL
        existing_res = await self.client.query(
            f"""
            SELECT id, token_ids, weights, updated_at
            FROM {self.table_name} FINAL
            WHERE id IN {{ids:Array(UInt64)}} AND length(token_ids) > 0
            """,
            parameters={"ids": doc_ids},
        )

        rows_to_insert = []

        # Компенсирующие записи с sign = -1 для вычитания старых частот триггером
        for old_id, old_t_ids, old_weights, old_updated in existing_res.result_rows:
            rows_to_insert.append([old_id, old_t_ids, old_weights, old_updated, -1])

        # 2. Регистрируем новые токены
        all_tokens = set()
        for doc in docs:
            all_tokens.update(doc.get("vec", {}).keys())
        await self._register_new_tokens(all_tokens)

        # 3. Формируем актуальные строки с sign = 1
        for doc in docs:
            vec = doc.get("vec", {})
            pairs = sorted(
                (self.vocab[token], float(weight))
                for token, weight in vec.items()
            )
            token_ids = [p[0] for p in pairs]
            weights = [p[1] for p in pairs]
            updated_at = doc.get("updated_at", datetime.now())
            rows_to_insert.append([int(doc["id"]), token_ids, weights, updated_at, 1])

        await self.client.insert(
            self.table_name,
            rows_to_insert,
            column_names=["id", "token_ids", "weights", "updated_at", "sign"],
        )

    def _select_filter_token_ids(self, query_vec: dict[str, float], top_n: int) -> list[int]:
        """Динамический отбор значимых токенов для фильтрации WHERE без сверхчастых слов."""
        informative = []
        fallback = []

        for token, weight in query_vec.items():
            t_id = self.vocab.get(token)
            if t_id is None:
                continue
            fallback.append((t_id, weight))
            if t_id not in self.stop_token_ids:
                informative.append((t_id, weight))

        candidates = informative if informative else fallback
        candidates.sort(key=lambda x: x[1], reverse=True)
        return [t_id for t_id, _ in candidates[:top_n]]

    async def search(
        self,
        query: str,
        # query_vec: dict[str, float],
        limit: int = 20,
        top_n: int | None = None,
        debug: bool = False,
    ) -> list[dict[str, Any]]:
        """
        Асинхронный поиск.
        Если debug=True, возвращает детальную разбивку вкладов токенов только для финальных limit строк.
        """
        if not query:
            return []
        query_vec = await sparse_client.embed_query(query)
        valid_items = [
            (self.vocab[t], float(w))
            for t, w in query_vec.items()
            if t in self.vocab
        ]
        if not valid_items:
            return []

        top_token_ids = self._select_filter_token_ids(
            query_vec,
            top_n or self.default_top_n,
        )
        if not top_token_ids:
            return []

        query_dense = np.zeros(self.max_id + 1, dtype=np.float32)
        for t_id, w in valid_items:
            query_dense[t_id] = w

        ext_data = ExternalData(
            file_name="q_vec",
            structure=[("w", "Float32")],
            data=query_dense.tobytes(),
        )

        # В отладочном режиме забираем массивы token_ids и weights только для топ-K результатов
        select_cols = "id, score, token_ids, weights" if debug else "id, score"

        sql = f"""
        WITH (SELECT groupArray(w) FROM q_vec) AS q_arr
        SELECT {select_cols}
        FROM
        (
            SELECT
                id,
                token_ids,
                weights,
                arraySum((t_id, w) -> w * q_arr[t_id + 1], token_ids, weights) AS score
            FROM {self.table_name} FINAL
            WHERE length(token_ids) > 0
              AND hasAny(token_ids, {{top_tokens:Array(UInt32)}})
            ORDER BY score DESC
            LIMIT {{limit:UInt32}}
        )
        ORDER BY score DESC
        """

        result = await self.client.query(
            sql,
            parameters={
                "top_tokens": top_token_ids,
                "limit": limit,
            },
            external_data=ext_data,
        )

        if not debug:
            return [{"id": row[0], "score": row[1]} for row in result.result_rows]

        # Формируем отладочные метрики на стороне Python для финальных N строк (занимает < 0.1 мс)
        query_token_count = len(query_vec)
        output = []
        for row in result.result_rows:
            doc_id, score, doc_t_ids, doc_weights = row
            contributions = []
            for t_id, doc_w in zip(doc_t_ids, doc_weights):
                q_w = float(query_dense[t_id])
                if q_w != 0.0:
                    token_str = self.id_to_token.get(t_id, f"unknown_{t_id}")
                    contributions.append((token_str, float(doc_w) * q_w))

            contributions.sort(key=lambda x: x[1], reverse=True)
            output.append(
                {
                    "id": doc_id,
                    "score": score,
                    "shared_tokens": len(contributions),
                    "doc_tokens": len(doc_t_ids),
                    "query_tokens": query_token_count,
                    "common_tokens": [c[0] for c in contributions],
                    "token_contributions": contributions,
                }
            )
        return output


# Пример запуска и тестирования
async def main():
    client = await clickhouse_connect.get_async_client(
        host="localhost",
        port=8123,
        username="default",
        password="",
    )

    store = AsyncSparseVectorStore(
        client=client,
        stop_doc_ratio=0.25,
        default_top_n=5,
    )
    await store.initialize()

    # Тестовый поиск
    sample_query = {"wine": 0.85, "cabernet": 0.92, "oak": 0.61}
    results = await store.search(sample_query, limit=10, debug=True)
    for item in results:
        print(item["id"], round(item["score"], 4), item["common_tokens"])

    await client.close()


if __name__ == "__main__":
    asyncio.run(main())
