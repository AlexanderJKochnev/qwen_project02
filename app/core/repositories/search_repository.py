# app.core.repository.search_repository.py
from datetime import datetime
from typing import List

from fastapi import HTTPException
from sqlalchemy import and_, desc, func, or_, select, text

# from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models.mixins import Search
from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
)
from app.core.types import ModelType


class SearchRepository:
    """
    ?используется?
    """

    model: ModelType | Search

    @classmethod
    async def search_all(
        cls,
        query_data,
        session: AsyncSession,
        limit: int = 10,
    ) -> List[ModelType]:
        """
        Выполняет высокопроизводительный поиск по одному из трех сценариев.
        """
        # Базовый селект
        model = cls.model
        stmt = select(model.id)

        # Сценарий 1 и Сценарий 2 работают одинаково на уровне БД:
        # Они используют чистый GIN-индекс по подготовленной FTS строке
        if query_data.scenario in (1, 2):
            stmt = stmt.where(
                model.search_vector.bool_op("@@")(
                    func.to_tsquery("simple", query_data.fts_query)
                )
            )
            # Так как сортировки нет, LIMIT 10 отработает с ранней остановкой (мгновенно)
            stmt = stmt.limit(limit)

        # Сценарий 3: Комбинированный поиск
        elif query_data.scenario == 3:
            stmt = stmt.where(
                # Шаг 1: Жестко режем базу по GIN-индексу (останется мизерный набор строк)
                model.search_vector.bool_op("@@")(
                    func.to_tsquery("simple", query_data.fts_query)
                ),
                # Шаг 2: Фильтруем этот мизерный набор в памяти (Seq Scan по LIKE)
                # Переводим в нижний регистр для независимости от регистра (ILIKE аналог через lower)
                func.lower(model.search_content).like(
                    f"%{query_data.like_term.lower()}%"
                ),
            ).limit(limit)

        result = await session.execute(stmt)
        return list(result.scalars().all())

    @classmethod
    async def search_keyset(
        cls, query_data, session: AsyncSession, limit: int
    ) -> List[int]:
        """Выполняет атомарный высокопроизводительный поиск ID."""

        # Запрашиваем только ID, используя переданную модель динамически
        model = cls.model
        stmt = select(model.id)

        # =====================================================================
        # СЦЕНАРИЙ 1: Настоящий Keyset по ID (Без сортировки)
        # =====================================================================
        if query_data.scenario == 1:
            stmt = stmt.where(
                model.search_vector.bool_op("@@")(
                    func.to_tsquery("simple", query_data.fts_query)
                )
            )
            # Если фронтенд передал last_id, отсекаем всё что до него
            if query_data.cursor is not None:
                stmt = stmt.where(model.id > query_data.cursor)

            stmt = stmt.order_by(model.id).limit(limit)

        # =====================================================================
        # СЦЕНАРИЙ 2: Имитация Keyset через OFFSET (Ранжирование по FTS)
        # =====================================================================
        elif query_data.scenario == 2:
            ts_query = func.to_tsquery("simple", query_data.fts_query)
            rank_expr = func.ts_rank_cd(model.search_vector, ts_query)

            stmt = stmt.where(model.search_vector.bool_op("@@")(ts_query))

            if query_data.cursor is not None:
                stmt = await SearchRepository._apply_rank_keyset(
                    stmt, query_data.cursor, rank_expr, session
                )

            # Важно: сортировка должна строго соответствовать логике сравнения в keyset
            stmt = stmt.order_by(desc(rank_expr), model.id).limit(limit)
        # =====================================================================
        # СЦЕНАРИЙ 3: Имитация Keyset через OFFSET (FTS + LIKE)
        # =====================================================================
        elif query_data.scenario == 3:
            ts_query = func.to_tsquery("simple", query_data.fts_query)
            rank_expr = func.ts_rank_cd(model.search_vector, ts_query)

            stmt = stmt.where(
                model.search_vector.bool_op("@@")(ts_query),
                func.lower(model.search_content).like(
                    f"%{query_data.like_term.lower()}%"
                ),
            )

            if query_data.cursor is not None:
                stmt = await SearchRepository._apply_rank_keyset(
                    stmt, query_data.cursor, rank_expr, session
                )

            stmt = stmt.order_by(desc(rank_expr), model.id).limit(limit)
        """ compiled_pg = stmt.compile(dialect=postgresql.dialect())
            print(str(compiled_pg))
            print("\n--- PARAMETERS ---")
            print(compiled_pg.params)
        """
        response = await session.execute(stmt)
        return list(response.scalars().all())

    @classmethod
    async def _apply_rank_keyset(
        cls, stmt, cursor_id: int, rank_expr, session: AsyncSession
    ):
        """
        Применяет фильтр составного Keyset-курсора (Rank, ID).
        Сначала находит ранг элемента-курсора, а затем отсекает всё, что было до него.
        """
        model = cls.model
        # 1. Вычисляем ранг элемента, который фронтенд прислал в качестве last_id
        cursor_rank_stmt = select(rank_expr).where(model.id == cursor_id)
        cursor_rank_result = await session.execute(cursor_rank_stmt)
        cursor_rank = cursor_rank_result.scalar()

        # Если вдруг такой ID не найден (например, товар удалили), возвращаем запрос без фильтра пагинации
        if cursor_rank is None:
            return stmt

        # 2. Применяем математическое условие сдвига страницы по двум полям
        return stmt.where(
            or_(
                # Условие А: Ранг строго меньше, чем у курсора (записи менее релевантны)
                rank_expr
                < cursor_rank,  # Условие Б: Ранг точно такой же, но физический ID больше
                and_(rank_expr == cursor_rank, model.id > cursor_id),
            )
        )


class SearchCHRepository:
    """
    для поиска по инвертированному индексу в clickhouse
    """

    model: ModelType
    CHUNK_SIZE = 50000  # Оптимальный размер чанка для ClickHouse

    @classmethod
    async def init_insert(
        cls,
        ch_repo: ClickHouseRepository,
        session: AsyncSession,
    ):
        """
        первое заполнение данными таблицы в clickhouse
        берем данные из pg_sql и никак не преобразовывая кидаем click
        (ответственность за преобразование не здесь)
        """
        model = cls.model
        # 0. колонки таблицы ch
        columns = ["id", "search_content", "updated_at"]
        # 1. получение данных из postgresql
        query = text(
            f"SELECT id, search_content, updated_at FROM {model.__tablename__}"
        ).execution_options(yield_per=cls.CHUNK_SIZE)
        result_stream = await session.stream(query)

        chunk = []
        total_count = 0
        # 2. Асинхронно читаем строки из Postgres кусками по CHUNK_SIZE
        async for partition in result_stream.partitions(cls.CHUNK_SIZE):
            # Превращаем строку Postgres в кортеж для ClickHouse
            # Если updated_at в Postgres может быть None, подставляем текущее время
            chunk = [
                (row.id, row.search_content, row.updated_at or datetime.now())
                for row in partition
            ]

            if not chunk:
                continue
            # 3. отправляем chunk в ClickHouse
            result = await ch_repo.bulk_insert2(chunk, columns)
            if not result:
                raise HTTPException(
                    status_code=500,
                    detail=f"ошибка добавления записей в таблицу {ch_repo.table_name}",
                )
            total_count += len(chunk)
            print(f"Отправлено в ClickHouse: {total_count} строк...")
            chunk.clear()
        print(f"Отправлено в ClickHouse: {total_count} строк... импорт завершен")
        return total_count

    @classmethod
    async def update_insert(
        cls,
        ch_repo: ClickHouseRepository,
        session: AsyncSession,
        ids: list,
    ):
        """
        обновление данных таблицы в clickhouse
        ids - список ids
        """
        model = cls.model
        # 0. колонки таблицы ch
        columns = ["id", "search_content", "updated_at"]
        # 1. получение данных из postgresql
        query = text(f"""
            SELECT id, search_content, updated_at
            FROM {model.__tablename__}
            WHERE id = ANY(:ids::integer[])
        """).execution_options(yield_per=cls.CHUNK_SIZE)

        # Правильно: параметры в stream()
        result_stream = await session.stream(query, {"ids": ids})

        chunk = []
        total_count = 0
        # 2. Асинхронно читаем строки из Postgres кусками по CHUNK_SIZE
        async for partition in result_stream.partitions(cls.CHUNK_SIZE):
            # Превращаем строку Postgres в кортеж для ClickHouse
            # Если updated_at в Postgres может быть None, подставляем текущее время
            chunk = [
                (row.id, row.search_content, row.updated_at or datetime.now())
                for row in partition
            ]

            if not chunk:
                continue
            # 3. отправляем chunk в ClickHouse
            result = await ch_repo.bulk_insert2(chunk, columns)
            if not result:
                raise HTTPException(
                    status_code=500,
                    detail=f"ошибка добавления записей в таблицу {ch_repo.table_name}",
                )
            total_count += len(chunk)
            print(f"Отправлено в ClickHouse: {total_count} строк...")
            chunk.clear()
        print(f"Отправлено в ClickHouse: {total_count} строк... импорт завершен")
        return total_count
