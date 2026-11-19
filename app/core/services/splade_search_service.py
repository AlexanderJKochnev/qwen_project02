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
from openai import AsyncOpenAI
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
from app.core.services.translate_service2 import TranslateService
from app.core.types import ModelType
from app.core.utils.common_utils import jprint
from app.core.utils.converters import get_top_5_scaled
from app.core.utils.project_config_utils import tbl_name
from app.dependencies import get_ch_client, get_openai_client


class InvertedSparseSearch(TranslateService):

    @classmethod
    async def splade_search_ids(
        cls,
        # openai_client: AsyncOpenAI,
        query: str,
        limit: int = 20,
        top_n: int | None = None,
    ) -> list[dict[str, Any]]:
        if not query:
            return []

        t0 = time.perf_counter()
        client = get_ch_client()
        openai_client = await get_openai_client()
        # перевод запроса
        async with db_manager.session_maker() as session:
            query = await cls.simple_search(session, openai_client, query)
        logger.info(f"{query=}")
        t1 = time.perf_counter()  # translate
        q_vec = await sparse_client.embed_query(query)
        # logger.info(f"q_vec")
        logger.pretty(q_vec, level="WARNING")
        # q_doc = await sparse_client.embed_documents(query)
        # logger.pretty(q_doc, title="query_doc:", level="INFO")
        t2 = time.perf_counter()  # embedding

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
        t3 = time.perf_counter()  # vocab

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
        t4 = time.perf_counter()  # search in ch
        timing = [
            f"translate = {(t1 - t0) * 1000:.1f}ms",
            f"embedding = {(t2 - t1) * 1000:.1f}ms",
            f"vocabular = {(t3 - t2) * 1000:.1f}ms",
            f"ch search = {(t4 - t3) * 1000:.1f}ms",
            f"total = {(t4 - t0) * 1000:.1f}ms",
        ]

        logger.pretty(
            timing, title=f"время обработки запроса: {query}", level="WARNING"
        )
        # f"Search '{query}': embed+vocab={(t1 - t0) * 1000:.1f}ms | ch_sql={(t2 - t1) * 1000:.1f}ms"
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
