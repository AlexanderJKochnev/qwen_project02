# app/tools2.py
"""
Управление SQL-триггерами для vector_tmp.

Применение файла триггеров идёт через `psql -f`, а не через
SQLAlchemy/asyncpg: asyncpg не поддерживает multi-statement в
prepared statement (`cannot insert multiple commands into a prepared
statement`), а файл содержит десятки DROP/CREATE, разделённых `;`,
включая тела функций в $function$ ... $function$.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Callable

from loguru import logger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

TRIGGERS_FILE = Path("/app/tmp/vector_triggers.sql")


# ---------------------------------------------------------------------------
# Очистка старых объектов
# ---------------------------------------------------------------------------


def get_cleanup_sql() -> str:
    """
    Один DO-блок: удаляет все триггеры и функции, чьё имя содержит 'vtmp'.
    Использует pg_trigger / pg_proc (а не information_schema) — видит объекты
    независимо от прав на таблицы.
    """
    return """
    DO $$
    DECLARE
        r RECORD;
    BEGIN
        -- 1) триггеры
        FOR r IN (
            SELECT tgname, tgrelid::regclass AS tbl
            FROM pg_trigger
            WHERE NOT tgisinternal
              AND tgname LIKE '%vtmp%'
        ) LOOP
            EXECUTE format('DROP TRIGGER IF EXISTS %I ON %s;', r.tgname, r.tbl);
        END LOOP;

        -- 2) функции
        FOR r IN (
            SELECT n.nspname, p.proname,
                   pg_get_function_identity_arguments(p.oid) AS args
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'public'
              AND p.proname LIKE '%vtmp%'
        ) LOOP
            EXECUTE format(
                'DROP FUNCTION IF EXISTS %I.%I(%s) CASCADE;',
                r.nspname, r.proname, r.args
            );
        END LOOP;
    END $$;
    """


# ---------------------------------------------------------------------------
# Применение файла триггеров через psql
# ---------------------------------------------------------------------------


async def apply_triggers_file_via_psql(
    *,
    host: str,
    port: int,
    user: str,
    password: str,
    database: str,
    file_path: Path = TRIGGERS_FILE,
    timeout: float = 120.0,
) -> bool:
    """
    Применяет SQL-файл через `psql -f`.
    Возвращает True при успехе, False — при ошибке (детали в логах).
    """
    if not file_path.exists():
        logger.warning(f"Файл триггеров не найден: {file_path}")
        return True

    content = file_path.read_text(encoding="utf-8")
    if not content.strip():
        logger.info(f"Файл триггеров пуст: {file_path}")
        return True

    cmd = [
        "psql",
        "-v",
        "ON_ERROR_STOP=1",
        "-h",
        host,
        "-p",
        str(port),
        "-U",
        user,
        "-d",
        database,
        "-f",
        str(file_path),
    ]
    env = {**os.environ, "PGPASSWORD": password}

    logger.info(f"Применяю триггеры через psql: {' '.join(cmd)}")

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        logger.error(
            "psql не найден в PATH. Установите postgresql-client в образ "
            "или используйте split_sql_script-вариант."
        )
        return False

    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        logger.error(f"psql не завершился за {timeout}с — прерван")
        return False

    out_s = out.decode(errors="replace")
    err_s = err.decode(errors="replace")

    if proc.returncode != 0:
        logger.error(
            f"psql вернул код {proc.returncode}\n"
            f"--- stderr ---\n{err_s}\n"
            f"--- stdout ---\n{out_s}"
        )
        return False

    logger.info(
        f"Триггеры применены успешно "
        f"(psql rc={proc.returncode}, stdout: {len(out_s)} байт)"
    )
    if out_s.strip():
        logger.debug(f"psql stdout:\n{out_s}")
    if err_s.strip():
        logger.warning(f"psql stderr (warnings/notices):\n{err_s}")
    return True


# ---------------------------------------------------------------------------
# Основная точка входа (вызывается из lifespan)
# ---------------------------------------------------------------------------


async def sync_and_register_triggers(
    session: AsyncSession,
    get_all_repo_func: Callable,
    *,
    db_host: str,
    db_port: int,
    db_user: str,
    db_password: str,
    db_name: str,
) -> None:
    """
    1. Читает TRIGGERS_FILE (если есть).
    2. Сносит старые объекты *vtmp*.
    3. Применяет файл через psql -f.
    4. Опрашивает репозитории, генерирует актуальный SQL.
    5. Если содержимое изменилось — пишет в файл (применится при следующем старте).
    """
    logger.info("sync_and_register_triggers: старт")
    old_sql_content = ""

    # --- ШАГ 1: применить существующий файл ---
    if TRIGGERS_FILE.exists():
        old_sql_content = TRIGGERS_FILE.read_text(encoding="utf-8")

        if old_sql_content.strip():
            # 1a. очистка — один DO-стейтмент, asyncpg съест
            try:
                await session.execute(text(get_cleanup_sql()))
                await session.commit()
                logger.info("Старые триггеры/функции *vtmp* удалены")
            except Exception as e:
                logger.error(f"Ошибка очистки старых триггеров: {e}")
                await session.rollback()
                return

            # 1b. накат файла через psql
            ok = await apply_triggers_file_via_psql(
                host=db_host,
                port=db_port,
                user=db_user,
                password=db_password,
                database=db_name,
            )
            if not ok:
                logger.error(
                    "Накат триггеров провалился — смотрите stderr psql выше. "
                    "Файл НЕ будет перезаписан, чтобы не потерять диагностику."
                )
                return

    # --- ШАГ 2: сгенерировать актуальный SQL из репозиториев ---
    new_triggers_list: list[str] = []
    try:
        repositories = get_all_repo_func()
    except Exception as e:
        logger.warning(f"Не удалось получить репозитории: {e}")
        return

    for repo_name, repo_cls in repositories.items():
        for method_name in ("generate_trigger_sql", "generate_delete_trigger_sql"):
            fn = getattr(repo_cls, method_name, None)
            if fn is None:
                continue
            try:
                if sql := fn():
                    new_triggers_list.append(sql)
            except Exception as e:
                logger.error(f"Ошибка {method_name} в {repo_name}: {e}")

    new_sql_content = "\n\n".join(new_triggers_list).strip()
    if not new_sql_content:
        logger.warning("Репозитории не сгенерировали ни одного триггера")
        return

    # --- ШАГ 3: сравнить и сохранить ---
    if old_sql_content.strip() == new_sql_content:
        logger.info("Структура триггеров не изменилась")
        return

    TRIGGERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    TRIGGERS_FILE.write_text(new_sql_content, encoding="utf-8")

    if old_sql_content.strip():
        logger.warning(
            "⚠️  Структура триггеров изменилась. Новый SQL сохранён в "
            f"{TRIGGERS_FILE}. Применится при следующем старте приложения."
        )
    else:
        logger.info(
            f"Создан файл триггеров {TRIGGERS_FILE}. "
            "Применится при следующем старте."
        )
