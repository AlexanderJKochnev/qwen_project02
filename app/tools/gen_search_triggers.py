#!/usr/bin/env python
# app/tools/gen_search_triggers.py
#
# Генератор триггеров для поддержки items.search_content
# =====================================================
# Правила:
#   1. ROOT = drinks — хаб. TARGET = items, колонка search_content.
#   2. Потомки ROOT ищутся обходом FK вниз по каталогу PG.
#   3. m2m-мост = таблица, у которой FK на ROOT + ещё FK на справочник
#      И у самой таблицы НЕТ собственных текстовых колонок (кроме FK/PK).
#      Для m2m в конкатенацию идёт только текст справочника (без a.<fk>_id).
#   4. leaf = таблица с собственными текстовыми колонками (translaterawdatas
#      сюда попадает: у него есть result/lang_origin/lang_result).
#      Пустые leaf (нет текстовых колонок) пропускаются.
#   5. parents ROOT (справочники, на которые смотрит drinks) — триггер
#      через цикл FOR v_drink_id IN SELECT id FROM drinks WHERE fk = NEW.id.
#   6. Идемпотентно: CREATE OR REPLACE FUNCTION + DROP TRIGGER IF EXISTS.
#
# Запуск:
#   docker compose exec -w /app -i app python -m app.tools.gen_search_triggers
#   APPLY=1 ... — применить к БД
#   WRITE_FILE=0 ... — печатать в stdout (по умолчанию пишет /app/tmp/triggers.sql)

import os
import sys
import pathlib
from sqlalchemy import create_engine, text
from app.core.config.database.db_config import settings_db

# sql - удаление всех триггеров перед созданием новых
DROP_SEARCH_OBJECTS = """
DO $$
DECLARE r RECORD;
BEGIN
    FOR r IN
        SELECT tgname, tgrelid::regclass AS tbl
        FROM pg_trigger
        WHERE tgname LIKE 'sc_trg_refresh_%'
    LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS %I ON %s', r.tgname, r.tbl);
    END LOOP;

    FOR r IN
        SELECT proname
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public'
          AND (proname LIKE 'sc_refresh_from_%'
               OR proname = 'refresh_items_search_content')
    LOOP
        EXECUTE format('DROP FUNCTION IF EXISTS public.%I() CASCADE', r.proname);
    END LOOP;
END $$;
"""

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
    "color",
    "lwin",
}

# Включать ли текстовые поля родителей ROOT (sources, producers, ...)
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
    """Возвращает (fk_graph, text_cols, col_types).

    fk_graph:  {child: [{fk_col, parent, parent_col, conname}, ...]}
    text_cols: {table: [col, ...]}  — только text-типа, без DENY_COLS
    col_types: {table: {col: data_type}} — все колонки (нужно для «мостов»)
    """
    with engine.connect() as conn:
        fk_rows = (
            conn.execute(
                text("""
            SELECT
                tc.table_name       AS child,
                kcu.column_name     AS fk_col,
                ccu.table_name      AS parent,
                ccu.column_name     AS parent_col,
                tc.constraint_name  AS conname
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
                "conname": r["conname"],
            }
        )

    col_types = {}
    text_cols = {}
    for r in col_rows:
        col_types.setdefault(r["table_name"], {})[r["column_name"]] = r["data_type"]
        if r["data_type"] in TEXT_TYPES and r["column_name"] not in DENY_COLS:
            text_cols.setdefault(r["table_name"], []).append(r["column_name"])

    return fk_graph, text_cols, col_types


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
    seen = {root}
    result = {}  # {child: fk_col_to_parent}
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


def classify_descendant(child, fk_graph, text_cols):
    """
    m2m  — у child есть FK на ROOT, ещё FK на другого родителя
            И нет собственных текстовых колонок (чистый мост).
    leaf — всё остальное (включая translaterawdatas: у него есть result).
    """
    fks = fk_graph.get(child, [])
    parents = [fk["parent"] for fk in fks]
    if ROOT_TABLE in parents and len(fks) >= 2 and not text_cols.get(child):
        return "m2m"
    return "leaf"


# ----------------------------------------------------------------
# SQL-выражения
# ----------------------------------------------------------------
def text_concat_expr(table: str, alias: str, text_cols: dict) -> str:
    """
    Собирает непустые текстовые поля таблицы в строку через SEP.
    Пустые/NULL/пробельные значения отбрасываются — разделители не висят.
    Возвращает ''::text, если у таблицы нет текстовых колонок.
    """
    cols = text_cols.get(table, [])
    if not cols:
        return "''::text"
    arr = ", ".join(f"{alias}.{q(c)}" for c in cols)
    return (
        f"(SELECT string_agg(trim(x), '{SEP}') "
        f"FROM unnest(ARRAY[{arr}]::text[]) AS x "
        f"WHERE x IS NOT NULL AND trim(x) <> '')"
    )


def build_refresh_function(fk_graph, text_cols):
    descendants = bfs_descendants(fk_graph, ROOT_TABLE)
    blocks = []

    # 1) сам ROOT
    blocks.append(("root", text_concat_expr(ROOT_TABLE, "r", text_cols), None))

    # 2) потомки
    for child, fk_col_to_parent in descendants.items():
        kind = classify_descendant(child, fk_graph, text_cols)

        if kind == "m2m":
            # второй родитель (не ROOT)
            others = [
                (fk["fk_col"], fk["parent"], fk["parent_col"])
                for fk in fk_graph.get(child, [])
                if fk["parent"] != ROOT_TABLE
            ]
            if not others:
                continue
            other_fk_col, other_table, other_pk = others[0]
            if not text_cols.get(other_table):
                continue
            # только текст справочника, без a.<other_fk_col>
            expr = text_concat_expr(other_table, "o", text_cols)
            blocks.append(
                (
                    "m2m",
                    expr,
                    {
                        "child": child,
                        "fk_col_to_root": fk_col_to_parent,
                        "other": other_table,
                        "fk_other": other_fk_col,
                        "fk_other_pk": other_pk,
                    },
                )
            )
            continue

        # leaf — пропускаем, если текстовых колонок нет
        if not text_cols.get(child):
            continue
        blocks.append(
            (
                "leaf",
                text_concat_expr(child, "c", text_cols),
                {
                    "child": child,
                    "fk_col_to_root": fk_col_to_parent,
                },
            )
        )

    # 3) parents ROOT
    if INCLUDE_ROOT_PARENTS:
        for parent, fk_col, parent_col in find_parents(fk_graph, ROOT_TABLE):
            if not text_cols.get(parent):
                continue
            blocks.append(
                (
                    "root_parent",
                    text_concat_expr(parent, "p", text_cols),
                    {
                        "parent": parent,
                        "fk_col": fk_col,
                        "parent_col": parent_col,
                    },
                )
            )

    # --- формируем SQL ---
    parts = []
    for kind, expr, meta in blocks:
        if kind == "root":
            parts.append(f"""(
        SELECT {expr} FROM {q(SCHEMA)}.{q(ROOT_TABLE)} r WHERE r.{q(ROOT_PK)} = p_drink_id
      )""")
        elif kind == "leaf":
            child = meta["child"]
            fk = meta["fk_col_to_root"]
            parts.append(f"""(
        SELECT string_agg({expr}, '{SEP}')
        FROM {q(SCHEMA)}.{q(child)} c
        WHERE c.{q(fk)} = p_drink_id
      )""")
        elif kind == "m2m":
            child = meta["child"]
            fk_root = meta["fk_col_to_root"]
            other = meta["other"]
            fk_o = meta["fk_other"]
            pk_o = meta["fk_other_pk"]
            parts.append(f"""(
        SELECT string_agg({expr}, '{SEP}')
        FROM {q(SCHEMA)}.{q(child)} a
        JOIN {q(SCHEMA)}.{q(other)} o ON o.{q(pk_o)} = a.{q(fk_o)}
        WHERE a.{q(fk_root)} = p_drink_id
      )""")
        elif kind == "root_parent":
            parent = meta["parent"]
            fk_col = meta["fk_col"]
            parts.append(f"""(
        SELECT {expr}
        FROM {q(SCHEMA)}.{q(ROOT_TABLE)} r
        JOIN {q(SCHEMA)}.{q(parent)} p ON p.{q(ROOT_PK)} = r.{q(fk_col)}
        WHERE r.{q(ROOT_PK)} = p_drink_id
      )""")

    body = (
        "concat_ws(\n      '" + SEP + "',\n      " + ",\n      ".join(parts) + "\n    )"
    )

    return f"""
-- ============================================================
-- refresh_items_search_content(drink_id)
-- ============================================================
CREATE OR REPLACE FUNCTION {q(SCHEMA)}.refresh_items_search_content(p_drink_id BIGINT)
RETURNS VOID AS $$
DECLARE
    v_text TEXT;
BEGIN
    SELECT {body}
    INTO v_text;

    UPDATE {q(SCHEMA)}.{q(TARGET_TABLE)}
    SET {q(TARGET_COL)} = COALESCE(v_text, ''),
        vector_status    = 'p',
        updated_at       = now()
    WHERE {q(TARGET_FK)} = p_drink_id AND {q(TARGET_COL)} IS DISTINCT FROM COALESCE(v_text, '');
    -- будим listener только если search_content реально изменился
    -- (FOUND = UPDATE затронул >= 1 строку)
    IF FOUND THEN
        PERFORM pg_notify('search_content_ready', p_drink_id::text);
    END IF;
END;
$$ LANGUAGE plpgsql;
"""


# ----------------------------------------------------------------
# Триггеры
# ----------------------------------------------------------------
def build_trigger_for_source(src: str, key_new: str, key_old: str) -> str:
    """
    Триггер для таблицы, где есть колонка drink_id напрямую
    (ROOT или потомки с fk_col_to_root).
    """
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


def build_trigger_for_parent(parent: str, fk_col: str) -> str:
    """
    Триггер для справочника, на который ссылается drinks.
    Находит все drinks с этим FK и пересобирает search_content.
    Работает и для DELETE (при условии, что FK на drinks
    ON DELETE SET NULL/CASCADE — иначе DELETE не пройдёт вообще).
    """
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

    IF TG_OP = 'UPDATE'
       AND OLD.{q(ROOT_PK)} IS DISTINCT FROM NEW.{q(ROOT_PK)} THEN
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

    # 1) ROOT + потомки (у них есть прямой доступ к drink_id)
    #    Триггер вешаем только если таблица реально участвует в сборке
    #    (leaf с текстом или m2m-мост).
    for src in [ROOT_TABLE] + list(descendants.keys()):
        if src == ROOT_TABLE:
            key_new, key_old = f"NEW.{q(ROOT_PK)}", f"OLD.{q(ROOT_PK)}"
        else:
            fk_col = descendants[src]
            # leaf без текстовых колонок — не нужен
            kind = classify_descendant(src, fk_graph, text_cols)
            if kind == "leaf" and not text_cols.get(src):
                continue
            key_new = f"NEW.{q(fk_col)}"
            key_old = f"OLD.{q(fk_col)}"
        out.append(build_trigger_for_source(src, key_new, key_old))

    # 2) parents ROOT
    if INCLUDE_ROOT_PARENTS:
        for parent, fk_col, _parent_col in find_parents(fk_graph, ROOT_TABLE):
            if not text_cols.get(parent):
                continue
            out.append(build_trigger_for_parent(parent, fk_col))

    return out


# ----------------------------------------------------------------
# main
# ----------------------------------------------------------------
def main():
    engine = create_engine(DB_URL)
    fk_graph, text_cols, _col_types = load_catalog(engine)

    descendants = bfs_descendants(fk_graph, ROOT_TABLE)
    print(f"ROOT={ROOT_TABLE}, потомков: {len(descendants)}")
    for c in descendants:
        kind = classify_descendant(c, fk_graph, text_cols)
        n = len(text_cols.get(c, []))
        print(f"  - {c:40s} [{kind:4s}] text_cols={n}")
    if INCLUDE_ROOT_PARENTS:
        parents = find_parents(fk_graph, ROOT_TABLE)
        print(f"parents {ROOT_TABLE}: {len(parents)}")
        for p, fk_col, _ in parents:
            n = len(text_cols.get(p, []))
            print(f"  - {p:40s} [parent] fk={fk_col} text_cols={n}")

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
            # делим по ';' аккуратно — наши SQL не содержат ';' в строках
            for stmt in sql.split(";\n"):
                stmt = stmt.strip()
                if not stmt or stmt.startswith("--"):
                    continue
                conn.execute(text(stmt))
        print("-- Применено.")


if __name__ == "__main__":
    main()
