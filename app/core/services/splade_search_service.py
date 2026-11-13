# app.core.service.splade_search_service.py
from typing import List, Type

from loguru import logger
from sqlalchemy import delete, select, update

from app.core.config.database.click_async import ch_manager
from app.core.config.database.db_async import db_manager
from app.core.config.project_config import settings
from app.core.models.vector_tmp import Vector_tmp
from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
    ClickHouseRepositoryFactory,
)
from app.core.types import ModelType


class SpladeCHService:
    """
    сервис для поиска по splade индексу
    0. проверка наличия таблицы
    """

    vector_tmp = Vector_tmp

    @staticmethod
    def sync_string(table_name: str):
        """
        скрипт прямого копирования и postgresql в clickhouse
        """
        PG_ALIAS = settings.PG_ALIAS
        POSTGRES_PORT = settings.POSTGRES_PORT
        POSTGRES_DB = settings.POSTGRES_DB
        POSTGRES_PASSWORD = settings.POSTGRES_PASSWORD
        POSTGRES_USER = settings.POSTGRES_USER
        VECTOR_STATUS = 'c'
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
    def tbl_name(model: Type[ModelType] | str) -> str:
        """
        имя таблицы в clickhouse в которой хранится индекс для таблицы postgresql
        как-то объединить с этой же функцией в sqlalchemy_repository.py
        """
        if isinstance(model, str):
            return f"{model.lower()}_{settings.COMPOSE_PROJECT_NAME}"
        return f"{model.__name__.lower()}_{settings.COMPOSE_PROJECT_NAME}"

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
