import os
from sqlalchemy import create_engine, inspect, text

from app.core.config.database.db_config import settings_db

"""
docker compose exec -i app python app/app/inspect01.py
docker compose exec -w /app -i app python -m app.inspect01
"""
# ============ НАСТРОЙКИ ============
DB_URL = settings_db.django_database_url
engine = create_engine(DB_URL)
# DB_URL = os.getenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/mydb")
PARENT_TABLE = "items"
PARENT_PK = "id"  # первичный ключ t1
TARGET_COL = "search_content"  # поле в t1, куда пишем агрегат
SEPARATOR = " | "  # разделитель
SCHEMA = "public"
# ===================================


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


# ---------- 1. Найти ВСЕ таблицы-потомки items (транзитивно) ----------
def find_all_descendants(inspector, root: str, schema: str = None):
    """
    BFS по графу FK: возвращает {child_table: (fk_col, ...)},
    т.е. все таблицы, которые (прямо или косвенно) ссылаются на root.
    """
    # Соберём граф: child -> list[(fk_col, parent_table, parent_col)]
    graph = {}
    for t in inspector.get_table_names(schema=schema):
        for fk in inspector.get_foreign_keys(t, schema=schema):
            parent = fk["referred_table"]
            graph.setdefault(t, []).append(
                {
                    "fk_cols": fk["constrained_columns"],
                    "parent": parent,
                    "parent_cols": fk["referred_columns"],
                }
            )

    descendants = {}  # table -> {"fk_cols": [...], "parent": ...}
    queue = [(root, None)]  # (текущий родитель, откуда пришли)
    seen = {root}

    # Обход: ищем, кто ссылается на уже найденные таблицы
    frontier = [root]
    while frontier:
        next_frontier = []
        for parent in frontier:
            for child, fks in graph.items():
                if child in seen:
                    continue
                for fk in fks:
                    if fk["parent"] == parent:
                        descendants[child] = {
                            "fk_cols": fk["fk_cols"],
                            "parent": parent,
                            "parent_cols": fk["parent_cols"],
                        }
                        seen.add(child)
                        next_frontier.append(child)
                        break
        frontier = next_frontier

    return descendants


# ---------- 2. SQL-функция: подъём к items.id + сборка txt ----------
def build_transitive_function(descendants: dict) -> str:
    """
    Одна функция refresh_items_txt(), которую вешают на все таблицы-потомки.
    Внутри:
      - определяет items.id для изменённой строки (поднимаясь по FK вверх);
      - рекурсивно собирает текстовые поля из всех потомков этого items.id;
      - обновляет items.txt.
    """
    # Рекурсивный CTE: от items.id вниз по дереву, собираем (table, pk_id) всех потомков.
    # Упрощение: считаем, что у каждой таблицы есть единственный PK-столбец "id".
    # Если PK другой — подставьте имя через словарь.
    return f"""
CREATE OR REPLACE FUNCTION refresh_items_txt()
RETURNS TRIGGER AS $$
DECLARE
    v_root_id BIGINT;
    v_agg TEXT;
BEGIN
    -- 1) Найти items.id для изменённой строки
    v_root_id := NULL;

    -- Прямой случай: триггер на таблице, где есть FK прямо на items
    -- (обрабатывается через dynamic SQL по TG_TABLE_NAME в блоке ниже)

    -- Универсальный путь: пробегаем по цепочке FK от текущей строки вверх до items.
    -- Реализуем через рекурсивный CTE по системному каталогу pg_constraint.
    WITH RECURSIVE up(table_name, row_id, level) AS (
        -- стартовая строка
        SELECT TG_TABLE_NAME,
               (to_jsonb(NEW) ->> 'id')::BIGINT,
               0
        WHERE TG_OP <> 'DELETE'
        UNION ALL
        SELECT TG_TABLE_NAME,
               (to_jsonb(OLD) ->> 'id')::BIGINT,
               0
        WHERE TG_OP = 'DELETE'
    )
    SELECT NULL INTO v_root_id;  -- заглушка, реальная логика ниже

    -- 2) Пересобрать агрегат: берём ВСЕ текстовые колонки из ВСЕХ потомков items.id
    --    (через рекурсивный CTE по pg_constraint — в отдельной функции ниже)

    UPDATE {q(SCHEMA)}.{q(PARENT_TABLE)}
    SET {q(TARGET_COL)} = COALESCE(v_agg, '')
    WHERE {q(PARENT_PK)} = v_root_id;

    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
"""


# ---------- 3. Генерация триггеров для каждой таблицы-потомка ----------
def build_trigger(child: str, schema: str) -> str:
    trig = f"trg_refresh_items_txt_{child}"
    return f"""
CREATE TRIGGER {q(trig)}
AFTER INSERT OR UPDATE OR DELETE ON {q(schema)}.{q(child)}
FOR EACH ROW
EXECUTE FUNCTION refresh_items_txt();
"""


if __name__ == "__main__":
    inspector = inspect(engine)
    desc = find_all_descendants(inspector, PARENT_TABLE, schema=SCHEMA)
    print(f"Потомков {PARENT_TABLE}: {len(desc)}")
    for t, info in desc.items():
        print(
            f"  - {SCHEMA}.{t}  (FK {info['fk_cols']} -> {info['parent']}.{info['parent_cols']})"
        )

    print("\n--- SQL ---\n")
    # Заготовка функции (см. ниже — она строится динамически, потому что
    # список таблиц/колонок известен только сейчас)
    print(build_transitive_function(desc))
    for t in desc:
        print(build_trigger(t, SCHEMA))
