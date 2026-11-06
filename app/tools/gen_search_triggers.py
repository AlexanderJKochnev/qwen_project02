#!/usr/bin/env python
# app/tools/gen_search_triggers.py
#
# Генератор триггеров для items.search_content.
# Стратегия:
#   1. Обходом FK вниз от ROOT (drinks) находим ВСЕХ потомков (любой уровень).
#   2. Для каждого потомка генерируем блок leaf_chain:
#      JOIN-цепочка от drinks до таблицы + все её текстовые колонки.
#   3. Плюс блок root (drinks) и блоки parents (справочники drinks).
#   4. Все блоки складываются в CTE all_text (UNION ALL).
#   5. Дедупликация: SELECT DISTINCT trim(x) FROM all_text WHERE trim(x) <> ''
#   6. string_agg → v_text → UPDATE items.
#
# Запуск:
#   docker compose exec -w /app -i app python -m app.tools.gen_search_triggers
#   APPLY=1 ... — применить к БД
#   WRITE_FILE=0 ... — печатать в stdout
#   WRITE_FILE=1 (по умолчанию) — писать в /app/tmp/triggers.sql

import os
import sys
import pathlib
from sqlalchemy import create_engine, inspect, text
from app.core.config.database.db_config import settings_db

# ============================ CONFIG ============================
DB_URL = settings_db.database_url
if "postgresql+asyncpg://" in DB_URL:
    DB_URL = DB_URL.replace("postgresql+asyncpg://", "postgresql://")

SCHEMA = "public"
ROOT_TABLE = "drinks"
ROOT_PK = "id"
TARGET_TABLE = "items"
TARGET_COL = "search_content"
TARGET_FK = "drink_id"
SEP = " | "

# Колонки, которые НЕ включаем в поисковый контент
DENY_COLS = {
    "id",
    "created_at",
    "updated_at",
    "image_path",
    "image_id",
    "search_content",
    "search_vector",
    "seaweed_fids",
    "vector_status",
}

INCLUDE_ROOT_PARENTS = True
OBJ_PREFIX = "sc_"
OUT_FILE = "/app/tmp/triggers.sql"
WRITE_FILE = os.getenv("WRITE_FILE", "1") == "1"
APPLY = os.getenv("APPLY", "0") == "1"
# ================================================================

TEXT_TYPES = {"text", "character varying", "character"}


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


# ----------------------------------------------------------------
# Каталог БД
# ----------------------------------------------------------------
def load_catalog(engine):
    with engine.connect() as conn:
        fk_rows = (
            conn.execute(
                text("""
            SELECT
                tc.table_name       AS child,
                kcu.column_name     AS fk_col,
                ccu.table_name      AS parent,
                ccu.column_name     AS parent_col
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema    = kcu.table_schema
            JOIN information_schema.constraint_column_usage ccu
              ON ccu.constraint_name = tc.constraint_name
             AND ccu.table_schema    = tc.table_schema
            WHERE tc.constraint_type = 'FOREIGN KEY'
              AND tc.table_schema    = :schema
        """),
                {"schema": SCHEMA},
            )
            .mappings()
            .all()
        )

        col_rows = (
            conn.execute(
                text("""
            SELECT table_name, column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = :schema
        """),
                {"schema": SCHEMA},
            )
            .mappings()
            .all()
        )

    fk_graph = {}
    for r in fk_rows:
        fk_graph.setdefault(r["child"], []).append(
            {
                "fk_col": r["fk_col"],
                "parent": r["parent"],
                "parent_col": r["parent_col"],
            }
        )

    text_cols = {}
    for r in col_rows:
        if r["data_type"] in TEXT_TYPES and r["column_name"] not in DENY_COLS:
            text_cols.setdefault(r["table_name"], []).append(r["column_name"])

    return fk_graph, text_cols


# ----------------------------------------------------------------
# Граф
# ----------------------------------------------------------------
def find_children(fk_graph, parent):
    return [
        (child, fk["fk_col"])
        for child, fks in fk_graph.items()
        for fk in fks
        if fk["parent"] == parent
    ]


def find_parents(fk_graph, child):
    return [
        (fk["parent"], fk["fk_col"], fk["parent_col"]) for fk in fk_graph.get(child, [])
    ]


def bfs_descendants(fk_graph, root):
    """
    BFS вниз от root. Возвращает {child: fk_col_to_parent}.
    fk_col_to_parent — колонка в child, которая ссылается на родителя по
    цепочке (не обязательно на root напрямую).
    """
    seen = {root}
    result = {}  # child -> fk_col_to_parent
    frontier = [root]
    while frontier:
        nxt = []
        for parent in frontier:
            for child, fk_col in find_children(fk_graph, parent):
                if child in seen:
                    continue
                seen.add(child)
                result[child] = fk_col
                nxt.append(child)
        frontier = nxt
    return result


def path_from_root(child, descendants, root, fk_graph):
    """
    Строит цепочку [(table, fk_col_to_parent), ...] от root к child.
    fk_col_to_parent — колонка в table, ссылающаяся на предыдущую таблицу цепочки.
    """
    chain = []
    cur = child
    while cur != root:
        fk_col = descendants[cur]
        # находим parent: тот, у кого fk_col ссылается на уже пройденную таблицу
        parent = None
        for fk in fk_graph.get(cur, []):
            if (
                fk["fk_col"] == fk_col
                and fk["parent"] in descendants
                and fk["parent"] != cur
            ):
                parent = fk["parent"]
                break
        if parent is None:
            # fk_col может ссылаться прямо на root
            for fk in fk_graph.get(cur, []):
                if fk["fk_col"] == fk_col and fk["parent"] == root:
                    parent = root
                    break
        if parent is None:
            break
        chain.append((cur, fk_col))
        cur = parent
    return list(reversed(chain))


# ----------------------------------------------------------------
# SQL-блоки
# ----------------------------------------------------------------
def col_selects(table, alias, text_cols, joins, where_clause):
    """
    Для каждой текстовой колонки таблицы — отдельный SELECT alias.col AS x.
    """
    cols = text_cols.get(table, [])
    parts = []
    for col in cols:
        parts.append(
            f"        SELECT {alias}.{q(col)} AS x\n"
            f"        FROM {q(SCHEMA)}.{q(ROOT_TABLE)} r\n"
            f"        {' '.join(joins)}\n"
            f"        {where_clause}"
        )
    return parts


def build_refresh_function(fk_graph, text_cols):
    descendants = bfs_descendants(fk_graph, ROOT_TABLE)
    selects = []

    # 1) ROOT — свои колонки
    selects.extend(
        col_selects(
            ROOT_TABLE,
            "r",
            text_cols,
            joins=[],
            where_clause=f"WHERE r.{q(ROOT_PK)} = p_drink_id",
        )
    )

    # 2) ВСЕ потомки (любой уровень) — leaf_chain
    for child in descendants:
        if not text_cols.get(child):
            continue
        chain = path_from_root(child, descendants, ROOT_TABLE, fk_graph)
        if not chain:
            continue
        joins = []
        prev_alias = "r"
        for i, (tbl, fk_col) in enumerate(chain, start=1):
            alias = f"j{i}"
            joins.append(
                f"JOIN {q(SCHEMA)}.{q(tbl)} {alias} ON {alias}.{q(ROOT_PK)} = {prev_alias}.{q(fk_col)}"
            )
            prev_alias = alias
        selects.extend(
            col_selects(
                child,
                prev_alias,
                text_cols,
                joins=joins,
                where_clause=f"WHERE r.{q(ROOT_PK)} = p_drink_id",
            )
        )

    # 3) parents ROOT (справочники drinks)
    if INCLUDE_ROOT_PARENTS:
        for parent, fk_col, _ in find_parents(fk_graph, ROOT_TABLE):
            if not text_cols.get(parent):
                continue
            selects.extend(
                col_selects(
                    parent,
                    "p",
                    text_cols,
                    joins=[
                        f"JOIN {q(SCHEMA)}.{q(parent)} p ON p.{q(ROOT_PK)} = r.{q(fk_col)}"
                    ],
                    where_clause=f"WHERE r.{q(ROOT_PK)} = p_drink_id",
                )
            )

    union_sql = "\n    UNION ALL\n".join(selects)

    return f"""
-- ============================================================
-- refresh_items_search_content(drink_id)
-- ============================================================
CREATE OR REPLACE FUNCTION {q(SCHEMA)}.refresh_items_search_content(p_drink_id BIGINT)
RETURNS VOID AS $$
DECLARE
    v_text TEXT;
BEGIN
    WITH all_text AS (
    {union_sql}
    )
    SELECT string_agg(x, '{SEP}')
    INTO v_text
    FROM (
        SELECT DISTINCT trim(x) AS x
        FROM all_text
        WHERE x IS NOT NULL AND trim(x) <> ''
        ORDER BY 1
    ) t;

    UPDATE {q(SCHEMA)}.{q(TARGET_TABLE)}
    SET {q(TARGET_COL)} = COALESCE(v_text, ''),
        vector_status   = 'p',
        updated_at      = now()
    WHERE {q(TARGET_FK)} = p_drink_id
      AND {q(TARGET_COL)} IS DISTINCT FROM COALESCE(v_text, '');

    IF FOUND THEN
        PERFORM pg_notify('search_content_ready', p_drink_id::text);
    END IF;
END;
$$ LANGUAGE plpgsql;
"""


# ----------------------------------------------------------------
# Триггеры
# ----------------------------------------------------------------
def build_trigger_for_source(src, key_new, key_old):
    func = f"{OBJ_PREFIX}refresh_from_{src}"
    trig = f"{OBJ_PREFIX}trg_refresh_{src}"
    return f"""
-- {src} (source)
CREATE OR REPLACE FUNCTION {q(SCHEMA)}.{q(func)}()
RETURNS TRIGGER AS $$
DECLARE
    v_drink_id BIGINT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_drink_id := {key_old};
        IF v_drink_id IS NOT NULL THEN
            PERFORM {q(SCHEMA)}.refresh_items_search_content(v_drink_id);
        END IF;
        RETURN NULL;
    END IF;

    v_drink_id := {key_new};
    IF v_drink_id IS NOT NULL THEN
        PERFORM {q(SCHEMA)}.refresh_items_search_content(v_drink_id);
    END IF;

    IF TG_OP = 'UPDATE' THEN
        v_drink_id := {key_old};
        IF v_drink_id IS NOT NULL THEN
            PERFORM {q(SCHEMA)}.refresh_items_search_content(v_drink_id);
        END IF;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS {q(trig)} ON {q(SCHEMA)}.{q(src)};
CREATE TRIGGER {q(trig)}
AFTER INSERT OR UPDATE OR DELETE ON {q(SCHEMA)}.{q(src)}
FOR EACH ROW EXECUTE FUNCTION {q(SCHEMA)}.{q(func)}();
"""


def build_trigger_for_parent(parent, fk_col):
    func = f"{OBJ_PREFIX}refresh_from_{parent}"
    trig = f"{OBJ_PREFIX}trg_refresh_{parent}"
    return f"""
-- {parent} (parent of {ROOT_TABLE})
CREATE OR REPLACE FUNCTION {q(SCHEMA)}.{q(func)}()
RETURNS TRIGGER AS $$
DECLARE
    v_drink_id BIGINT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        FOR v_drink_id IN
            SELECT {q(ROOT_PK)} FROM {q(SCHEMA)}.{q(ROOT_TABLE)}
            WHERE {q(fk_col)} = OLD.{q(ROOT_PK)}
        LOOP
            PERFORM {q(SCHEMA)}.refresh_items_search_content(v_drink_id);
        END LOOP;
        RETURN NULL;
    END IF;

    FOR v_drink_id IN
        SELECT {q(ROOT_PK)} FROM {q(SCHEMA)}.{q(ROOT_TABLE)}
        WHERE {q(fk_col)} = NEW.{q(ROOT_PK)}
    LOOP
        PERFORM {q(SCHEMA)}.refresh_items_search_content(v_drink_id);
    END LOOP;

    IF TG_OP = 'UPDATE' AND OLD.{q(ROOT_PK)} IS DISTINCT FROM NEW.{q(ROOT_PK)} THEN
        FOR v_drink_id IN
            SELECT {q(ROOT_PK)} FROM {q(SCHEMA)}.{q(ROOT_TABLE)}
            WHERE {q(fk_col)} = OLD.{q(ROOT_PK)}
        LOOP
            PERFORM {q(SCHEMA)}.refresh_items_search_content(v_drink_id);
        END LOOP;
    END IF;

    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS {q(trig)} ON {q(SCHEMA)}.{q(parent)};
CREATE TRIGGER {q(trig)}
AFTER INSERT OR UPDATE OR DELETE ON {q(SCHEMA)}.{q(parent)}
FOR EACH ROW EXECUTE FUNCTION {q(SCHEMA)}.{q(func)}();
"""


def build_triggers(fk_graph, text_cols):
    out = []
    descendants = bfs_descendants(fk_graph, ROOT_TABLE)

    # 1) ROOT + потомки
    for src in [ROOT_TABLE] + list(descendants.keys()):
        if src == ROOT_TABLE:
            key_new, key_old = f"NEW.{q(ROOT_PK)}", f"OLD.{q(ROOT_PK)}"
        else:
            fk_col = descendants[src]
            if not text_cols.get(src):
                continue
            key_new = f"NEW.{q(fk_col)}"
            key_old = f"OLD.{q(fk_col)}"
        out.append(build_trigger_for_source(src, key_new, key_old))

    # 2) parents ROOT
    if INCLUDE_ROOT_PARENTS:
        for parent, fk_col, _ in find_parents(fk_graph, ROOT_TABLE):
            if not text_cols.get(parent):
                continue
            out.append(build_trigger_for_parent(parent, fk_col))

    return out


# ----------------------------------------------------------------
# main
# ----------------------------------------------------------------
def main():
    engine = create_engine(DB_URL)
    fk_graph, text_cols = load_catalog(engine)

    descendants = bfs_descendants(fk_graph, ROOT_TABLE)
    print(f"ROOT={ROOT_TABLE}, потомков: {len(descendants)}")
    for c in descendants:
        n = len(text_cols.get(c, []))
        print(f"  - {c:40s} text_cols={n}")
    if INCLUDE_ROOT_PARENTS:
        parents = find_parents(fk_graph, ROOT_TABLE)
        print(f"parents {ROOT_TABLE}: {len(parents)}")
        for p, fk_col, _ in parents:
            n = len(text_cols.get(p, []))
            print(f"  - {p:40s} text_cols={n}")

    parts = [build_refresh_function(fk_graph, text_cols)]
    parts.extend(build_triggers(fk_graph, text_cols))
    sql = "\n".join(parts)

    if WRITE_FILE:
        out = pathlib.Path(OUT_FILE)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(sql, encoding="utf-8")
        print(f"\nЗаписано: {out} ({len(sql)} байт)", file=sys.stderr)
    else:
        print(sql)

    if APPLY:
        with engine.begin() as conn:
            for stmt in sql.split(";\n"):
                s = stmt.strip()
                if not s or s.startswith("--"):
                    continue
                conn.execute(text(s))
        print("-- Применено.")


if __name__ == "__main__":
    main()
