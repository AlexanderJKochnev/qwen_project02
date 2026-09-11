# app/core/config/database/db_async.py
# асинхронный драйвер
import asyncio

from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import (
    create_async_engine,
    async_sessionmaker,
    AsyncSession,
)
from sqlalchemy.pool import NullPool
from sqlalchemy import text
from loguru import logger
from starlette.requests import Request

from app.core.config.database.db_config import settings_db


class TrackedAsyncSession(AsyncSession):
    """
    обертка для AsyncSession:
    мониторинг активности подключение к pg
    и запуск BackgroundTasks
    """

    # Устанавливаются в get_db для каждой сессии
    _app_state = None
    _background_tasks = None

    async def flush(self, *args, **kwargs):
        # logger.critical(f"1. flush: {self.new=}, {self.dirty=}, {self.deleted=}")
        logger.warning(
            f"FLUSH: session_id={id(self)} BEFORE new={len(self.new)} dirty={len(self.dirty)} deleted={len(self.deleted)}"
        )
        changes = self._collect_changes()
        logger.warning(f"FLUSH: collected changes={changes}")
        result = await super().flush(*args, **kwargs)
        self._schedule(changes)
        return result

    async def commit(self, *args, **kwargs):
        # logger.critical(f"1. commit: {self.new=}, {self.dirty=}, {self.deleted=}")
        logger.warning(
            f"COMMIT: session_id={id(self)} BEFORE new={len(self.new)} dirty={len(self.dirty)} deleted={len(self.deleted)}"
        )
        changes = self._collect_changes()
        logger.warning(f"COMMIT: collected changes={changes}")
        result = await super().commit(*args, **kwargs)
        self._schedule(changes)
        return result

    def _schedule(self, changes):
        # logger.warning(f"SCHEDULE: id(self)={id(self)} bg={self._background_tasks}")
        if not changes:
            return
        if self._background_tasks is not None:
            # FastAPI сам запустит после ответа
            # self._background_tasks.add_task(handle_changes, changes, self._app_state)
            logger.warning(f"1.{changes=}================")
        else:
            logger.warning(f"2.{changes=}================")
            pass
            # Fallback - свой asyncio - не желательно
            # asyncio.create_task(handle_changes(changes, self._app_state))

    def _collect_changes(self):
        # logger.critical(f"{self.new=}, {self.dirty=}, {self.deleted=}")
        changes = []
        for obj in self.new:
            logger.critical("NEW")
            logger.critical(f"{type(obj)=}")
            logger.critical(f", {obj.__tablename__=}")
            changes.append(
                {
                    "table": obj.__tablename__,
                    "id": getattr(obj, "id", None),
                    "operation": "CREATE",
                }
            )
        for obj in self.dirty:
            logger.critical("UPDATE")
            logger.critical(f"{type(obj)=}")
            logger.critical(f", {obj.__tablename__=}")
            changes.append(
                {
                    "table": obj.__tablename__,
                    "id": getattr(obj, "id", None),
                    "operation": "UPDATE",
                }
            )
        for obj in self.deleted:
            logger.critical("DELETE")
            logger.critical(f"{type(obj)=}")
            logger.critical(f", {obj.__tablename__=}")
            changes.append(
                {
                    "table": obj.__tablename__,
                    "id": getattr(obj, "id", None),
                    "operation": "DELETE",
                }
            )
        return changes


class DatabaseManager:
    engine = None
    session_maker = None
    connection_string = None

    @classmethod
    def __init__(cls):
        cls.connection_string = settings_db.database_url
        # Создаем Engine (Singleton)
        cls.engine = create_async_engine(
            settings_db.database_url,
            echo=settings_db.DB_ECHO_LOG,
            poolclass=NullPool,
            connect_args={
                "prepared_statement_cache_size": 0,
                "statement_cache_size": 0,
            },
            # ВАЖНО: отключаем встроенный пул SQLAlchemy
            # connect_args={"server_settings": {"extra_float_digits": "3",
            #                                   "statement_timeout": "30000"}},
            # Опционально: таймаут 30 сек
            # все что ниже только для прямого соединения
            # pool_pre_ping=True,
            # pool_size=settings_db.POOL_SIZE,
            # max_overflow=settings_db.MAX_OVERFLOW,
            # pool_recycle=settings_db.POOL_RECYCLE
        )

        # Создаем фабрику сессий
        cls.session_maker = async_sessionmaker(
            bind=cls.engine,
            expire_on_commit=False,
            # class_=AsyncSession,
            class_=TrackedAsyncSession,
            autoflush=False,
        )

    @classmethod
    async def close(cls):
        if cls.engine:
            await cls.engine.dispose()

    @classmethod
    async def check_connection(cls):
        """Проверка физического соединения с БД"""
        if cls.session_maker is None:
            raise RuntimeError(
                "DatabaseManager не инициализирован! Вызовите init() сначала."
            )

        async with cls.session_maker() as session:
            try:
                # Выполняем простейший запрос
                await session.execute(text("SELECT 1"))
                return True
            except Exception as e:
                logger.error(f"PostgreSQL Connection Error: {e}")
                raise e


async def get_db(request: Request, background_tasks: BackgroundTasks):
    async with DatabaseManager.session_maker() as session:
        session._background_tasks = background_tasks
        session._app_state = request.app.state
        # logger.warning(f"GET_DB: bg={background_tasks} id={id(background_tasks)}")
        logger.warning(f"GET_DB: session_id={id(session)}")
        try:
            yield session
            logger.warning(
                f"GET_DB BEFORE COMMIT: id(session)={id(session)} bg={session._background_tasks}"
            )
            await session.commit()  # Опционально: автокоммит при успехе
            logger.warning(
                f"GET_DB AFTER YIELD: session_id={id(session)} new={len(session.new)} dirty={len(session.dirty)}"
            )
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def get_dbi():
    """
    получение сессии без аргументов
    """
    async with DatabaseManager.session_maker() as session:
        logger.warning("get_dbi()}")
        # logger.warning(f"APP: app={app_state=}")
        try:
            yield session
            logger.warning(
                f"GET_DB BEFORE COMMIT: id(session)={id(session)} bg={session._background_tasks}"
            )
            await session.commit()  # Опционально: автокоммит при успехе
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db_extensions():
    """Инициализация расширений PostgreSQL"""
    async with DatabaseManager.session_maker() as session:
        # Установка расширений pg_trgm, если оно еще не установлено
        # await session.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm;"))
        await session.execute(text("CREATE EXTENSION IF NOT EXISTS intarray;"))
        await session.execute(text("CREATE EXTENSION IF NOT EXISTS unaccent;"))
        # 2. Создание IMMUTABLE функции-обертки для unaccent
        # Используем стандартные теги $$ для разметки тела функции в PostgreSQL
        await session.execute(text("""
                    CREATE OR REPLACE FUNCTION public.immutable_unaccent(text)
                    RETURNS text AS $$
                        SELECT public.unaccent($1);
                    $$ LANGUAGE sql IMMUTABLE PARALLEL SAFE;
                """))
        await session.commit()
