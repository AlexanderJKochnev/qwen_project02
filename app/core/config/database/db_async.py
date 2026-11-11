# app/core/config/database/db_async.py
# асинхронный драйвер
from pathlib import Path

from fastapi import BackgroundTasks, Depends
from loguru import logger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.requests import Request

from app.core.config.database.db_config import settings_db
from app.core.config.project_config import settings
from app.service_registry import get_all_repo
from app.tools2.scripts import sync_and_register_triggers


class TrackedAsyncSession(AsyncSession):
    """
    обертка для AsyncSession:
    мониторинг активности подключение к pg
    и запуск BackgroundTasks
    ! ЭТА СЕССИЯ ХРАНИТ ССЫЛКУ НА app.state и background_tasks
      ПОЭТОМУ НЕ НУЖНО ТАЩИТЬ ИЗ РОУТЕРА ДО repositories эти данные по отдельности
    дополнительно можно переписать flush и commit отлавливать ORM действия
    """

    # Устанавливаются в get_db для каждой сессии
    _app_state = None
    _background_tasks = None

    async def flush(self, *args, **kwargs):
        changes = self._collect_changes()
        result = await super().flush(*args, **kwargs)
        self._schedule(changes)
        return result

    async def commit(self, *args, **kwargs):
        changes = self._collect_changes()
        result = await super().commit(*args, **kwargs)
        self._schedule(changes)
        return result

    def _schedule(self, changes):
        """
        сохраняем логи ORM изменений
        non-ORM изменения не регистрируются
        """
        if not changes:
            return
        if self._background_tasks is not None:
            # сюда вставляем запуск background tasks
            # FastAPI сам запустит после ответа
            # self._background_tasks.add_task(handle_changes, changes, self._app_state)
            pass
        else:
            pass
            # Fallback - свой asyncio - не желательно
            # asyncio.create_task(handle_changes(changes, self._app_state))

    def _collect_changes(self):
        """
        сделанные изменения
        """
        changes = []
        for obj in self.new:
            changes.append(
                {
                    "table": obj.__tablename__,
                    "id": getattr(obj, "id", None),
                    "operation": "CREATE",
                }
            )
        for obj in self.dirty:
            changes.append(
                {
                    "table": obj.__tablename__,
                    "id": getattr(obj, "id", None),
                    "operation": "UPDATE",
                }
            )
        for obj in self.deleted:
            changes.append(
                {
                    "table": obj.__tablename__,
                    "id": getattr(obj, "id", None),
                    "operation": "DELETE",
                }
            )
        return changes


class DatabaseManager:
    def __init__(self):
        self.engine = None
        self.session_maker = None
        self.connection_string = None

    def init(self):
        """Инициализация пула. Безопасно вызывать многократно."""
        if self.session_maker is not None:
            return

        self.connection_string = settings_db.database_url
        # Создаем Engine (Singleton)
        self.engine = create_async_engine(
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
        self.session_maker = async_sessionmaker(
            bind=self.engine,
            expire_on_commit=False,
            # class_=AsyncSession,
            class_=TrackedAsyncSession,
            autoflush=False,
        )

    async def close(self):
        if self.engine:
            await self.engine.dispose()
            self.engine = None
            self.session_maker = None

    async def check_connection(self):
        """Проверка физического соединения с БД"""
        if self.session_maker is None:
            raise RuntimeError("DatabaseManager не инициализирован!")
        async with self.session_maker() as session:
            try:
                await session.execute(text("SELECT 1"))
                return True
            except Exception as e:
                logger.error(f"PostgreSQL Connection Error: {e}")
                raise e

        async with self.session_maker() as session:
            try:
                # Выполняем простейший запрос
                await session.execute(text("SELECT 1"))
                return True
            except Exception as e:
                logger.error(f"PostgreSQL Connection Error: {e}")
                raise e


db_manager = DatabaseManager()


def get_app_state(request: Request):
    return request.app.state


async def get_db(background_tasks: BackgroundTasks, app_state=Depends(get_app_state)):
    """
    получение сессии с доп. аргументами (request.app.state и BackgroundTasks)
    можно получить доступ к спец аргументам в non-fastapi методах
    НЕ МЕНЯТЬ !!! ОТСЮДА БЕРУТ request и background_tasks
    """

    if db_manager.session_maker is None:
        raise RuntimeError("DatabaseManager не инициализирован в FastAPI приложении!")

    async with db_manager.session_maker() as session:
        session._background_tasks = background_tasks
        session._app_state = app_state

        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def get_dbi():
    """Получение сессии без аргументов."""
    if db_manager.session_maker is None:
        raise RuntimeError("DatabaseManager не инициализирован в FastAPI приложении!")

    async with db_manager.session_maker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db_extensions():
    """Инициализация расширений PostgreSQL"""
    # TRIGGERS_FILE = Path("/app/tmp/triggers.sql")
    TRIGGERS_FILE = Path(settings.TRIGGERS_FILE)
    # два ниже НЕ ИСПОЛЬЗУЮТСЯ
    vector_tmp_after_insert = """ -- 1. Создаем триггерную функцию
CREATE OR REPLACE FUNCTION notify_search_content_ready()
RETURNS TRIGGER AS $$
BEGIN
    -- Отправляем NOTIFY в канал 'search_content_ready'.
    -- В качестве полезной нагрузки (payload) передаем ID созданной записи,
    -- приведенный к текстовому типу.
    PERFORM pg_notify('search_content_ready', NEW.id::text);
    
    -- Для AFTER-триггеров возвращаемое значение не имеет значения, но принято возвращать NEW
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 2. Привязываем функцию к таблице vector_tmp на событие AFTER INSERT
CREATE TRIGGER trigger_vector_tmp_after_insert
AFTER INSERT ON vector_tmp
FOR EACH ROW
EXECUTE FUNCTION notify_search_content_ready();
 """
    vector_tmp_after_update = """
    DROP TRIGGER IF EXISTS trigger_vector_tmp_after_update ON "vector_tmp";
CREATE OR REPLACE FUNCTION notify_search_content_filled()
RETURNS TRIGGER AS $$
BEGIN
    -- Отправляем NOTIFY в канал 'search_content_ready'.
    -- В качестве полезной нагрузки (payload) 'vector_tmp_embed',
    -- приведенный к текстовому типу.
    PERFORM pg_notify('search_content_ready', 'vector_tmp_embed');
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 2. Привязываем функцию к таблице vector_tmp на событие AFTER UPDATE
CREATE TRIGGER trigger_vector_tmp_after_update
AFTER UPDATE ON vector_tmp
FOR EACH ROW
EXECUTE FUNCTION notify_search_content_filled();
    """

    # Cкрипт 0: сБрос триггеров
    vector_tmp_after_insert_drop_trigger = """
    DROP TRIGGER IF EXISTS "trigger_vector_tmp_after_insert" ON "public"."vector_tmp";
    """
    vector_tmp_after_update_drop_trigger = """
    DROP TRIGGER IF EXISTS trigger_vector_tmp_after_update ON "public"."vector_tmp";
    """

    # Скрипт 1: Только создание функции
    vector_tmp_after_insert_function = """
    CREATE OR REPLACE FUNCTION notify_search_content_ready()
    RETURNS TRIGGER AS $$
    BEGIN
        -- Просто пингуем канал, без NEW.id::text, чтобы исключить ошибки типов
        PERFORM pg_notify('search_content_ready', '');
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql;
    """
    vector_tmp_after_update_function = """
    CREATE OR REPLACE FUNCTION notify_search_content_filled()
RETURNS TRIGGER AS $$
BEGIN
    -- Отправляем NOTIFY в канал 'search_content_ready'.
    -- В качестве полезной нагрузки (payload) 'vector_tmp_embed',
    -- приведенный к текстовому типу.
    PERFORM pg_notify('search_content_ready', 'vector_tmp_embed');
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
    """

    # Скрипт 2: Только создание триггера
    vector_tmp_after_insert_trigger = """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trigger_vector_tmp_after_insert') THEN
            CREATE TRIGGER trigger_vector_tmp_after_insert
            AFTER INSERT ON vector_tmp
            FOR EACH ROW
            EXECUTE FUNCTION notify_search_content_ready();
        END IF;
    END $$;
    """
    vector_tmp_after_update_trigger = """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trigger_vector_tmp_after_update') THEN
            CREATE TRIGGER trigger_vector_tmp_after_update
            AFTER UPDATE ON vector_tmp
            FOR EACH ROW
            EXECUTE FUNCTION notify_search_content_filled();
        END IF;
    END $$;
    """

    if db_manager.session_maker is None:
        raise RuntimeError("DatabaseManager не инициализирован в FastAPI приложении!")

    async with db_manager.session_maker() as session:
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
        # активируем pgvector
        await session.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))
        # --- триггеры для search_content ---
        await session.execute(text(vector_tmp_after_insert_drop_trigger))
        await session.execute(text(vector_tmp_after_update_drop_trigger))
        
        await session.execute(text(vector_tmp_after_insert_function))
        await session.execute(text(vector_tmp_after_update_function))
        
        await session.execute(text(vector_tmp_after_insert_trigger))
        await session.execute(text(vector_tmp_after_update_trigger))
        await session.commit()

        await sync_and_register_triggers(session, get_all_repo, "Item")
        await session.commit()
        """
        if TRIGGERS_FILE.exists():
            logger.info(f"Пересоздаю триггеры search_content из {TRIGGERS_FILE}")
            # 2.1 сносим все старые объекты (в т.ч. осиротевшие)
            await session.execute(text(DROP_SEARCH_OBJECTS))
            await session.commit()

            sql = TRIGGERS_FILE.read_text(encoding="utf-8")
            # psql-скрипт содержит $$...$$; asyncpg/sqlalchemy не умеют
            # выполнять несколько стейтментов за раз через execute().
            # Режем по ';' с учётом dollar-quoted блоков — см. helper ниже.
            for stmt in split_sql_statements(sql):
                if stmt.strip():
                    await session.execute(text(stmt))
            await session.commit()
            logger.info(f"Триггеры search_content применены из {TRIGGERS_FILE}")
        else:
            logger.warning(
                "Файл %s не найден — триггеры search_content НЕ применены. "
                "Сгенерируйте: docker compose exec -w /app -i app "
                "python -m app.tools.gen_search_triggers",
                TRIGGERS_FILE,
            )
        """


"""
запуск
# Инициализируем изолированный пул соединений для процесса Воркера
    try:
        db_manager.init()
        await db_manager.check_connection()
        logger.info("DatabaseManager успешно инициализирован для ARQ воркера")
    except Exception as e:
        logger.critical(f"Критическая ошибка инициализации БД в воркере: {e}")
        raise e

async def on_shutdown(ctx):
    logger.info("Закрытие пула соединений воркера...")
    await db_manager.close()

остановка
# Инициализируем изолированный пул соединений для процесса Воркера
    try:
        db_manager.init()
        await db_manager.check_connection()
        logger.info("DatabaseManager успешно инициализирован для ARQ воркера")
    except Exception as e:
        logger.critical(f"Критическая ошибка инициализации БД в воркере: {e}")
        raise e

async def on_shutdown(ctx):
    logger.info("Закрытие пула соединений воркера...")
    await db_manager.close()


"""
