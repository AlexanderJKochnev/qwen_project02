# app.tools2.py
"""
триггеры
"""

from pathlib import Path
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from loguru import logger

TRIGGERS_FILE = Path("/app/tmp/vector_triggers.sql")


def get_cleanup_sql() -> str:
    """
    Генерирует PL/pgSQL блок для динамического удаления всех функций и триггеров,
    имена которых содержат '_vtmp_'. Это гарантирует очистку 'осиротевших' объектов.
    """
    return """
    DO $$
    DECLARE
        r RECORD;
    BEGIN
        -- 1. Удаляем триггеры
        FOR r IN (SELECT trigger_name, event_object_table
                  FROM information_schema.triggers
                  WHERE trigger_name LIKE '%_vtmp_%')
        LOOP
            EXECUTE 'DROP TRIGGER IF EXISTS ' || quote_ident(r.trigger_name) || ' ON ' || quote_ident(r.event_object_table) || ' CASCADE;';
        END LOOP;

        -- 2. Удаляем триггерные функции
        FOR r IN (SELECT routine_name
                  FROM information_schema.routines
                  WHERE routine_schema = 'public' AND routine_name LIKE '%_vtmp_%')
        LOOP
            EXECUTE 'DROP FUNCTION IF EXISTS ' || quote_ident(r.routine_name) || '() CASCADE;';
        END LOOP;
    END $$;
    """


async def sync_and_register_triggers(session: AsyncSession, get_all_repo_func) -> None:
    """
    Регистрирует существующие триггеры из файла, опрашивает репозитории
    и проверяет наличие изменений.
    """
    # --- ШАГ 1: Чтение и накат старых (текущих) триггеров из файла ---
    old_sql_content = ""
    if TRIGGERS_FILE.exists():
        try:
            old_sql_content = TRIGGERS_FILE.read_text(encoding="utf-8")
            logger.critical("-------------OLD_SQL_CONTENT---------------")
            print(old_sql_content)
            if old_sql_content.strip():
                logger.info(f"Пересоздаю триггеры векторов из {TRIGGERS_FILE}")

                # Очищаем все старые объекты с суффиксом _vtmp_
                logger.critical("-----------get_clean_up---------------")
                print(get_cleanup_sql())
                await session.execute(text(get_cleanup_sql()))

                # Выполняем сохраненный SQL-скрипт триггеров
                await session.execute(text(old_sql_content))
                await session.commit()
        except Exception as e:
            logger.error(f"Ошибка при накате существующих триггеров: {e}")
            await session.rollback()

    # --- ШАГ 2: Сбор новых триггеров из репозиториев ---
    new_triggers_list = []

    try:
        # Получаем словарь всех репозиториев {имя_модели: объект_репозитория}
        repositories = get_all_repo_func()
    except Exception as e:
        logger.warning(
            f"Не удалось получить репозитории (возможно, импорты не завершены): {e}"
        )
        return

    for repo_name, repo_cls in repositories.items():
        # Проверяем наличие методов генерации триггеров
        gen_upsert = getattr(repo_cls, "generate_trigger_sql", None)
        gen_delete = getattr(repo_cls, "generate_delete_trigger_sql", None)

        if gen_upsert:
            try:
                if sql := gen_upsert():
                    new_triggers_list.append(sql)
            except Exception as e:
                logger.error(
                    f"Ошибка generate_trigger_sql в репозитории {repo_name}: {e}"
                )

        if gen_delete:
            try:
                if sql := gen_delete():
                    new_triggers_list.append(sql)
            except Exception as e:
                logger.error(
                    f"Ошибка generate_delete_trigger_sql в репозитории {repo_name}: {e}"
                )

    # Объединяем все сгенерированные триггеры в один текст
    new_sql_content = "\n\n".join(new_triggers_list).strip()

    # --- ШАГ 3: Сравнение и обновление файла ---
    if not new_sql_content:
        return

    if old_sql_content.strip() != new_sql_content:
        # Обеспечиваем существование директории /app/tmp
        TRIGGERS_FILE.parent.mkdir(parents=True, exist_ok=True)
        TRIGGERS_FILE.write_text(new_sql_content, encoding="utf-8")

        # Если файл уже существовал и контент изменился — выдаем предупреждение
        if old_sql_content.strip():
            logger.warning(
                "⚠️ ОБНАРУЖЕНЫ ИЗМЕНЕНИЯ В СТРУКТУРЕ ТРИГГЕРОВ! "
                "Обновленный SQL сохранен в файл. Новые триггеры вступят в силу "
                "ПРИ СЛЕДУЮЩЕЙ ПЕРЕЗАГРУЗКЕ приложения."
            )
        else:
            logger.info(
                f"Создан новый файл триггеров: {TRIGGERS_FILE}. Они применятся при следующем запуске."
            )
