import os
from sqlalchemy import create_engine, inspect, text

from app.core.config.database.db_config import settings_db

"""
docker compose exec -i app python app/app/inspect01.py
docker compose exec -w /app -i app python -m app.inspect01
"""
# ============ НАСТРОЙКИ ============
DB_URL = settings_db.django_database_url
# DB_URL = os.getenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/mydb")
PARENT_TABLE = "items"
PARENT_PK = "id"  # первичный ключ t1
TARGET_COL = "search_content"  # поле в t1, куда пишем агрегат
SEPARATOR = " | "  # разделитель
# ===================================

engine = create_engine(DB_URL)


def quote_ident(name: str) -> str:
    """Экранирование идентификатора PostgreSQL."""
    return '"' + name.replace('"', '""') + '"'


def get_text_columns(inspector, table_name: str, schema: str = None):
    """Возвращает список текстовых колонок (varchar, text) в таблице."""
    cols = []
    for col in inspector.get_columns(table_name, schema=schema):
        # Приводим тип к строке; для text/varchar/character varying
        type_str = str(col["type"]).lower()
        if any(t in type_str for t in ("text", "varchar", "character varying", "char")):
            cols.append(col["name"])
    return cols


def find_dependent_tables(inspector, parent_table: str, schema: str = None):
    """
    Возвращает список зависимых таблиц (имя, схема) и для каждой — список колонок FK,
    которые ссылаются на parent_table.
    """
    deps = []
    for table_name in inspector.get_table_names(schema=schema):
        if table_name == parent_table:
            continue
        fks = inspector.get_foreign_keys(table_name, schema=schema)
        for fk in fks:
            if fk["referred_table"] == parent_table:
                deps.append(
                    {
                        "table": table_name,
                        "schema": schema,
                        "constrained_columns": fk[
                            "constrained_columns"
                        ],  # колонки в дочерней таблице
                        "referred_columns": fk[
                            "referred_columns"
                        ],  # колонки в parent_table (обычно PK)
                    }
                )
                break
    return deps


def build_trigger_sql(
    dep: dict, parent_table: str, parent_pk: str, target_col: str, sep: str
) -> str:
    """
    Генерирует SQL для функции и триггера для одной зависимой таблицы.
    """
    child = dep["table"]
    schema = dep["schema"]
    child_fk_col = dep["constrained_columns"][
        0
    ]  # предполагаем один FK-столбец для простоты

    # Полное имя таблицы с схемой (если задана)
    def full_name(t: str) -> str:
        return f"{quote_ident(schema)}.{quote_ident(t)}" if schema else quote_ident(t)

    child_full = full_name(child)
    parent_full = full_name(parent_table)
    func_name = f"refresh_{parent_table}_{target_col}_from_{child}"
    trigger_name = f"trg_refresh_{target_col}_{child}"

    # Текстовые колонки дочерней таблицы (кроме FK)
    inspector = inspect(engine)
    text_cols = get_text_columns(inspector, child, schema=schema)
    if not text_cols:
        return f"-- {child}: нет текстовых колонок, пропуск\n"

    # Формируем выражение конкатенации для строки
    concat_expr = (
        f"concat_ws('{sep}', "
        + ", ".join(f"COALESCE({quote_ident(c)}, '')" for c in text_cols)
        + ")"
    )
    # COALESCE для пустой строки, чтобы не было NULL
    concat_expr = f"COALESCE({concat_expr}, '')"

    # Для INSERT/UPDATE: NEW содержит данные строки, надо взять FK-значение.
    # Для DELETE: OLD содержит удаляемую строку.
    # После изменения дочерней таблицы пересчитываем t1.txt для затронутого parent_pk.

    sql = f"""
-- ============================================================
-- Триггер для {child} -> обновление {parent_table}.{target_col}
-- ============================================================
CREATE OR REPLACE FUNCTION {quote_ident(func_name)}()
RETURNS TRIGGER AS $$
DECLARE
    v_parent_id INT;  -- тип подставьте под ваш PK (или TEXT/UUID)
    v_agg TEXT;
BEGIN
    -- Определяем parent_id в зависимости от операции
    IF TG_OP = 'DELETE' THEN
        v_parent_id := OLD.{quote_ident(child_fk_col)};
    ELSE
        v_parent_id := NEW.{quote_ident(child_fk_col)};
    END IF;

    -- Пересобираем агрегат из всех оставшихся строк дочерней таблицы
    SELECT string_agg({concat_expr}, '{sep}')
    INTO v_agg
    FROM {child_full}
    WHERE {quote_ident(child_fk_col)} = v_parent_id;

    -- Обновляем txt в родительской таблице
    UPDATE {parent_full}
    SET {quote_ident(target_col)} = COALESCE(v_agg, '')
    WHERE {quote_ident(parent_pk)} = v_parent_id;

    RETURN NULL;  -- AFTER trigger
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER {quote_ident(trigger_name)}
AFTER INSERT OR UPDATE OR DELETE ON {child_full}
FOR EACH ROW
EXECUTE FUNCTION {quote_ident(func_name)}();

"""
    return sql


def main():
    inspector = inspect(engine)
    deps = find_dependent_tables(inspector, PARENT_TABLE)

    if not deps:
        print(f"Не найдено таблиц, ссылающихся на {PARENT_TABLE}.")
        return

    print(f"Найдено зависимых таблиц: {len(deps)}")
    for d in deps:
        print(
            f"  - {d['table']} (FK: {d['constrained_columns']} -> {d['referred_columns']})"
        )

    all_sql = []
    for dep in deps:
        sql = build_trigger_sql(dep, PARENT_TABLE, PARENT_PK, TARGET_COL, SEPARATOR)
        all_sql.append(sql)

    full_sql = "\n".join(all_sql)
    print("\n--- Сгенерированный SQL ---\n")
    print(full_sql)

    # Опционально: выполнить на сервере
    # with engine.begin() as conn:
    #     for stmt in full_sql.split(";\n\n"):
    #         stmt = stmt.strip()
    #         if stmt:
    #             conn.execute(text(stmt))


if __name__ == "__main__":
    main()
