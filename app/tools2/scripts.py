# app/tools2/scripts.py
"""
Управление SQL-триггерами для vector_tmp.

Применение файла триггеров идёт по одному стейтменту через asyncpg:
asyncpg не поддерживает multi-statement в prepared statement
(`cannot insert multiple commands into a prepared statement`),
а psql в образе приложения (Alpine) нет — поэтому парсим SQL сами.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, List

from loguru import logger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.project_config import settings

# TRIGGERS_FILE = Path("/app/tmp/vector_triggers.sql")
TRIGGERS_FILE = Path(settings.TRIGGERS_FILE)

# ---------------------------------------------------------------------------
# Парсер SQL: режет по ';' вне $tag$ ... $tag$ и '...'
# ---------------------------------------------------------------------------

_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")


def split_sql_script(sql: str) -> List[str]:
    """
    Режет SQL-скрипт на отдельные стейтменты по ';'.

    Корректно обрабатывает:
      - dollar-quoted строки: $$ ... $$, $function$ ... $function$, $body$ ... $body$
      - single-quoted строки: '...' с '' как экранированием
      - line-комментарии: -- ...
      - block-комментарии: /* ... */

    Возвращает список стейтментов без завершающих ';'.
    Пустые стейтменты (из-за лишних ';' или комментариев) отбрасываются.
    """
    result: List[str] = []
    buf: List[str] = []
    i, n = 0, len(sql)
    in_dollar: str | None = None
    in_single = False
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        # --- внутри line-комментария ---
        if in_line_comment:
            buf.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue

        # --- внутри block-комментария ---
        if in_block_comment:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append("/")
                i += 2
                in_block_comment = False
                continue
            i += 1
            continue

        # --- внутри dollar-quoted ---
        if in_dollar:
            if sql.startswith(in_dollar, i):
                buf.append(in_dollar)
                i += len(in_dollar)
                in_dollar = None
                continue
            buf.append(ch)
            i += 1
            continue

        # --- внутри single-quoted ---
        if in_single:
            buf.append(ch)
            if ch == "'":
                if nxt == "'":
                    buf.append("'")
                    i += 2
                    continue
                in_single = False
            i += 1
            continue

        # --- вне всех блоков ---
        if ch == "-" and nxt == "-":
            buf.append("--")
            i += 2
            in_line_comment = True
            continue

        if ch == "/" and nxt == "*":
            buf.append("/*")
            i += 2
            in_block_comment = True
            continue

        if ch == "'":
            buf.append(ch)
            i += 1
            in_single = True
            continue

        if ch == "$":
            m = _DOLLAR_TAG_RE.match(sql, i)
            if m:
                tag = m.group(0)
                buf.append(tag)
                i += len(tag)
                in_dollar = tag
                continue
            buf.append(ch)
            i += 1
            continue

        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                result.append(stmt)
            buf = []
            i += 1
            continue

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        result.append(tail)
    return result


# ---------------------------------------------------------------------------
# Очистка старых объектов *vtmp*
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
        FOR r IN (
            SELECT tgname, tgrelid::regclass AS tbl
            FROM pg_trigger
            WHERE NOT tgisinternal
              AND tgname LIKE '%vtmp%'
        ) LOOP
            EXECUTE format('DROP TRIGGER IF EXISTS %I ON %s;', r.tgname, r.tbl);
        END LOOP;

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
# Применение файла триггеров по стейтментам
# ---------------------------------------------------------------------------


async def apply_triggers_file_via_session(
    session: AsyncSession,
    file_path: Path = TRIGGERS_FILE,
) -> bool:
    """
    Читает SQL-файл, режет на стейтменты и выполняет по одному через asyncpg.
    Возвращает True при полном успехе, False — при первой ошибке (детали в логах).
    """
    if not file_path.exists():
        logger.warning(f"Файл триггеров не найден: {file_path}")
        return True

    content = file_path.read_text(encoding="utf-8")
    if not content.strip():
        logger.info(f"Файл триггеров пуст: {file_path}")
        return True

    statements = split_sql_script(content)
    logger.info(f"Применяю {len(statements)} стейтментов из {file_path.name}")

    for idx, stmt in enumerate(statements, 1):
        if not stmt.strip():
            continue
        try:
            await session.execute(text(stmt))
        except Exception as e:
            logger.error(
                f"Стейтмент #{idx}/{len(statements)} упал:\n"
                f"--- SQL ---\n{stmt[:600]}\n"
                f"--- ERROR ---\n{e}"
            )
            await session.rollback()
            return False

    await session.commit()
    logger.info(f"Все {len(statements)} стейтментов применены успешно")
    return True


# ---------------------------------------------------------------------------
# Основная точка входа (вызывается из lifespan)
# ---------------------------------------------------------------------------


async def sync_and_register_triggers(
    session: AsyncSession, get_all_repo_func: Callable, model_name: str = "Item"
) -> None:
    """
    1. Читает TRIGGERS_FILE (если есть).
    2. Сносит старые объекты *vtmp*.
    3. Применяет файл по стейтментам через asyncpg.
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

            # 1b. накат файла по стейтментам
            ok = await apply_triggers_file_via_session(session)
            if not ok:
                logger.error(
                    "Накат триггеров провалился — смотрите SQL и ошибку выше. "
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
                if sql := fn(model_name):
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
