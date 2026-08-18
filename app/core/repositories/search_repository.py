# app.core.repository.search_repository.py
from datetime import datetime
from typing import List

from loguru import logger
from sqlalchemy import and_, desc, or_, select, func, text

# from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.repositories.clickhouse_repository import ClickHouseRepositoryFactory
from app.core.types import ModelType


class SearchRepository:
    """
    ?используется?
    """

    @classmethod
    async def search_all(
        cls,
        query_data,
        model: ModelType,
        session: AsyncSession,
        limit: int = 10,
    ) -> List[ModelType]:
        """
        Выполняет высокопроизводительный поиск по одному из трех сценариев.
        """
        # Базовый селект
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

    @staticmethod
    async def search_keyset(
        query_data, model, session: AsyncSession, limit: int
    ) -> List[int]:
        """Выполняет атомарный высокопроизводительный поиск ID."""

        # Запрашиваем только ID, используя переданную модель динамически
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
                    stmt, model, query_data.cursor, rank_expr, session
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
                    stmt, model, query_data.cursor, rank_expr, session
                )

            stmt = stmt.order_by(desc(rank_expr), model.id).limit(limit)
        """ compiled_pg = stmt.compile(dialect=postgresql.dialect())
            print(str(compiled_pg))
            print("\n--- PARAMETERS ---")
            print(compiled_pg.params)
        """
        response = await session.execute(stmt)
        return list(response.scalars().all())

    @staticmethod
    async def _apply_rank_keyset(
        stmt, model, cursor_id: int, rank_expr, session: AsyncSession
    ):
        """
        Применяет фильтр составного Keyset-курсора (Rank, ID).
        Сначала находит ранг элемента-курсора, а затем отсекает всё, что было до него.
        """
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

    CHUNK_SIZE = 50000  # Оптимальный размер чанка для ClickHouse

    @classmethod
    async def init_insert(
        cls,
        model: ModelType,
        # repo_factory: ClickHouseRepositoryFactory,
        session: AsyncSession,
    ):
        """
        первое заполнение данными таблицы в clickhouse
        """
        # query = text("SELECT id, search_content, updated_at FROM items")
        query = text(
            f"SELECT id, search_content, updated_at FROM {model.__tablename__}"
        )
        logger.warning("tier 1")
        result_stream = await session.stream(query)
        chunk = []
        total_count = 0
        # 2. Асинхронно читаем строки из Postgres по одной
        logger.warning("tier 2")
        async for row in result_stream:
            # Превращаем строку Postgres в кортеж для ClickHouse
            # Если updated_at в Postgres может быть None, подставляем текущее время
            row_date = row.updated_at if row.updated_at else datetime.now()
            logger.warning("tier 3")
            chunk.append((row.id, row.search_content, row_date))
        # 3. Как только чанк наполнился — отправляем его в ClickHouse
        if len(chunk) >= cls.CHUNK_SIZE:
            total_count += len(chunk)
            print(f"Отправлено в ClickHouse: {total_count} строк...")
            logger.info(f"{chunk[0]}")
            chunk.clear()
        if chunk:
            total_count += len(chunk)
            print(f"Отправлено в ClickHouse: {total_count} строк...")
            logger.info(f"{chunk[0]}")
            chunk.clear()
        return total_count
