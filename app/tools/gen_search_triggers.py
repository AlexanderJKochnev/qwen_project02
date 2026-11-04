#!/usr/bin/env python
# app/tools/gen_search_triggers.py
#
# Генератор триггеров для поддержки items.search_content
# =====================================================
# Правила (задаются в CONFIG):
#   1. ROOT      — таблица-хаб (drinks). search_content пишется в items.
#   2. TARGET    — таблица, куда пишем (items) + колонка (search_content) + FK на ROOT (drink_id).
#   3. Потомки ROOT находятся обходом FK вниз по графу.
#   4. Для каждого потомка:
#        - если это m2m-мост (есть ещё один FK на справочник),
#          тянем текстовые колонки справочника через JOIN;
#        - иначе — текстовые колонки самой таблицы.
#   5. Текстовые = data_type IN ('text','character varying','character')
#        минус DENY_COLS (служебные) минус TARGET-колонка.
#   6. Справочники, на которые смотрит ROOT напрямую (sources, producers, ...),
#        опционально включаются как «parents ROOT» (INCLUDE_ROOT_PARENTS).

import os
import sys
from sqlalchemy import create_engine, text
from app.core.config.database.db_config import settings_db

# ============================ CONFIG ============================
DB_URL = settings_db.django_database_url
if "postgresql+asyncpg://" in DB_URL:
    DB_URL = DB_URL.replace("postgresql+asyncpg://", "postgresql://")

SCHEMA = "public"
ROOT_TABLE = "drinks"  # хаб, чьи потомки интересуют
TARGET_TABLE = "items"  # куда пишем агрегат
TARGET_COL = "search_content"  # целевая колонка
TARGET_FK = "drink_id"  # FK в TARGET на ROOT
ROOT_PK = "id"
SEP = " | "

# Колонки, которые НЕ включаем в поисковый контент (служебные/картинки/служебные id)
DENY_COLS = {
    "id",
    "created_at",
    "updated_at",
    "image_path",
    "image_id",
    "search_content",
    "search_vector",
    "seaweed_fids",
    # "display_name",  # если нужно — уберите
}

# Включать ли текстовые поля родителей ROOT (sources, producers, sites, ...)
INCLUDE_ROOT_PARENTS = True

# Префикс имён создаваемых объектов, чтобы легко чистить
OBJ_PREFIX = "sc_"  # search_content
# ================================================================

TEXT_TYPES = {"text", "character varying", "character"}


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def load_catalog(engine):
    """Читает все FK и текстовые колонки из каталога PG."""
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

    # fk graph: child -> list of {fk_col, parent, parent_col}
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

    # text cols per table
    text_cols = {}
    for r in col_rows:
        if r["data_type"] in TEXT_TYPES and r["column_name"] not in DENY_COLS:
            text_cols.setdefault(r["table_name"], []).append(r["column_name"])

    return fk_graph, text_cols


def find_children(fk_graph, parent, only_col=None):
    """Возвращает [(child, fk_col)] — кто ссылается на parent."""
    res = []
    for child, fks in fk_graph.items():
        for fk in fks:
            if fk["parent"] == parent and (
                only_col is None or fk["fk_col"] == only_col
            ):
                res.append((child, fk["fk_col"]))
    return res


def find_parents(fk_graph, child):
    """Возвращает [(parent, fk_col)] — на кого ссылается child."""
    return [(fk["parent"], fk["fk_col"]) for fk in fk_graph.get(child, [])]


def bfs_descendants(fk_graph, root):
    """Все потомки root (BFS), {child: fk_col_to_parent}."""
    seen = {root}
    result = {}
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


def classify_descendant(fk_graph, child):
    """
    m2m-мост = у child >= 2 FK, один из них на ROOT_TABLE, второй — на справочник.
    Возвращает (kind, {fk_col: (parent_table, parent_col)}) где kind ∈ {'m2m','leaf'}.
    """
    parents = {
        fk["fk_col"]: (fk["parent"], fk["parent_col"]) for fk in fk_graph.get(child, [])
    }
    if ROOT_TABLE in {p[0] for p in parents.values()} and len(parents) >= 2:
        # m2m: мост
        return "m2m", parents
    return "leaf", parents


def text_concat_expr(table: str, alias: str, text_cols: dict) -> str:
    """concat_ws(SEP, COALESCE(a.col1,''), ...) для таблицы, или ''::text если нет колонок."""
    cols = text_cols.get(table, [])
    if not cols:
        return "''::text"
    parts = ", ".join(f"COALESCE({alias}.{q(c)}, '')" for c in cols)
    return f"concat_ws('{SEP}', {parts})"


def build_refresh_function(fk_graph, text_cols):
    """
    Собирает тело функции refresh_items_search_content(p_drink_id BIGINT).
    Блоки:
      1) ROOT_TABLE (drinks) — сам
      2) каждый потомок:
           leaf  -> text_cols(child)
           m2m   -> text_cols(child) + text_cols(other_parent) через JOIN
      3) (опционально) parents ROOT — text_cols(parent) через JOIN
    """
    descendants = bfs_descendants(fk_graph, ROOT_TABLE)
    blocks = []

    # 1) root
    blocks.append(("root", text_concat_expr(ROOT_TABLE, "r", text_cols), None))

    # 2) потомки
    for child, fk_col_to_parent in descendants.items():
        kind, parents = classify_descendant(fk_graph, child)
        # находим родителя (кто из parents = потомок по цепочке)
        # для m2m — второй FK (не на root и не на другого потомка)
        child_cols = text_cols.get(child, [])
        if kind == "m2m":
            # второй parent = не ROOT_TABLE
            other = [(col, p) for col, p in parents.items() if p[0] != ROOT_TABLE]
            if other:
                other_col, (other_table, other_pk) = other[0]
                expr = (
                    f"concat_ws('{SEP}', "
                    f"COALESCE(a.{q(other_col)}, ''), "  # id — не текст, пропустим
                    f"{text_concat_expr(other_table, 'o', text_cols)}"
                    f")"
                )
                blocks.append(
                    (
                        "m2m",
                        expr,
                        {
                            "child": child,
                            "other": other_table,
                            "fk_other": other_col,
                            "fk_other_pk": other_pk,
                        },
                    )
                )
                continue
        # leaf или m2m без второго FK
        blocks.append(
            ("leaf", text_concat_expr(child, "c", text_cols), {"child": child})
        )

    # 3) parents ROOT (sources, producers, sites, ...)
    root_parents = find_parents(fk_graph, ROOT_TABLE)
    if INCLUDE_ROOT_PARENTS:
        for parent, fk_col in root_parents:
            expr = text_concat_expr(parent, "p", text_cols)
            blocks.append(("root_parent", expr, {"parent": parent, "fk_col": fk_col}))

    # --- формируем SQL тела функции ---
    parts = []
    for kind, expr, meta in blocks:
        if kind == "root":
            parts.append(f"""(
        SELECT {expr} FROM {q(SCHEMA)}.{q(ROOT_TABLE)} r WHERE r.{q(ROOT_PK)} = p_drink_id
      )""")
        elif kind == "leaf":
            child = meta["child"]
            fk_col = descendants[child]
            parts.append(f"""(
        SELECT string_agg({expr}, '{SEP}')
        FROM {q(SCHEMA)}.{q(child)} c
        WHERE c.{q(fk_col)} = p_drink_id
      )""")
        elif kind == "m2m":
            child = meta["child"]
            fk_col = descendants[child]
            other = meta["other"]
            fk_other = meta["fk_other"]
            fk_other_pk = meta["fk_other_pk"]
            parts.append(f"""(
        SELECT string_agg({expr}, '{SEP}')
        FROM {q(SCHEMA)}.{q(child)} a
        JOIN {q(SCHEMA)}.{q(other)} o ON o.{q(fk_other_pk)} = a.{q(fk_other)}
        WHERE a.{q(fk_col)} = p_drink_id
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
CREATE OR REPLACE FUNCTION {q(SCHEMA)}.refresh_items_search_content(p_drink_id BIGINT)
RETURNS VOID AS $$
DECLARE
    v_text TEXT;
BEGIN
    SELECT {body}
    INTO v_text;

    UPDATE {q(SCHEMA)}.{q(TARGET_TABLE)}
    SET {q(TARGET_COL)} = COALESCE(v_text, '')
    WHERE {q(TARGET_FK)} = p_drink_id;
END;
$$ LANGUAGE plpgsql;
"""


def build_triggers(fk_graph):
    """
    Для каждой таблицы-источника генерирует:
      - функцию-обёртку (для DROP/CREATE)
      - триггер AFTER INSERT OR UPDATE OR DELETE FOR EACH ROW
    Возвращает список SQL-строк.
    """
    descendants = bfs_descendants(fk_graph, ROOT_TABLE)
    sources = [ROOT_TABLE] + list(descendants.keys())
    # parents ROOT тоже источники (если INCLUDE_ROOT_PARENTS)
    if INCLUDE_ROOT_PARENTS:
        sources += [p for p, _ in find_parents(fk_graph, ROOT_TABLE)]

    out = []
    for src in sources:
        # как получить drink_id из NEW/OLD строки src?
        if src == ROOT_TABLE:
            key_expr = "NEW.id"
            key_expr_old = "OLD.id"
        elif src in descendants:
            # идём по цепочке вверх до drinks
            chain = []
            cur = src
            while cur != ROOT_TABLE:
                fk = descendants[cur]
                chain.append((cur, fk))
                # parent = тот, чей fk_col == fk; найдём
                parent = None
                for p_fk in fk_graph.get(cur, []):
                    if p_fk["fk_col"] == fk and p_fk["parent"] != cur:
                        # надо убедиться, что parent — тоже потомок или root
                        if (
                            p_fk["parent"] == ROOT_TABLE
                            or p_fk["parent"] in descendants
                        ):
                            parent = p_fk["parent"]
                            break
                if parent is None:
                    break
                cur = parent
            # упрощение: чаще всего src — прямой потомок drinks.
            # Для более глубоких цепочек сгенерируем JOIN через CTE.
            if len(chain) == 1 and chain[0][0] == src:
                key_expr = f"NEW.{q(descendants[src])}"
                key_expr_old = f"OLD.{q(descendants[src])}"
            else:
                # общий случай: SELECT r.id FROM drinks r JOIN ... WHERE <src>.id = NEW.id
                joins = []
                prev_table, prev_alias = ROOT_TABLE, "r"
                # восстановим путь
                path = [src]
                c = src
                while c != ROOT_TABLE:
                    p = None
                    for p_fk in fk_graph.get(c, []):
                        if (
                            p_fk["parent"] == ROOT_TABLE
                            or p_fk["parent"] in descendants
                        ):
                            p = p_fk["parent"]
                            break
                    if p is None:
                        break
                    path.append(p)
                    c = p
                path = list(reversed(path))  # [drinks, ..., src]
                cur_alias = "r"
                for i, t in enumerate(path[1:], start=1):
                    alias = f"t{i}"
                    fk_col = descendants[t]  # FK t -> path[i-1]
                    joins.append(
                        f"JOIN {q(SCHEMA)}.{q(t)} {alias} ON {alias}.{q(fk_col)} = {cur_alias}.{q(ROOT_PK)}"
                    )
                    cur_alias = alias
                key_expr = (
                    f"(SELECT r.{q(ROOT_PK)} FROM {q(SCHEMA)}.{q(ROOT_TABLE)} r "
                    f"{' '.join(joins)} WHERE {cur_alias}.id = NEW.id LIMIT 1)"
                )
                key_expr_old = key_expr.replace("NEW.id", "OLD.id")

        func_name = f"{OBJ_PREFIX}refresh_from_{src}"
        trig_name = f"{OBJ_PREFIX}trg_refresh_{src}"
        out.append(f"""
CREATE OR REPLACE FUNCTION {q(SCHEMA)}.{q(func_name)}()
RETURNS TRIGGER AS $$
DECLARE
    v_drink_id BIGINT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_drink_id := {key_expr_old};
        IF v_drink_id IS NOT NULL THEN
            PERFORM {q(SCHEMA)}.refresh_items_search_content(v_drink_id);
        END IF;
        RETURN NULL;
    END IF;

    v_drink_id := {key_expr};
    IF v_drink_id IS NOT NULL THEN
        PERFORM {q(SCHEMA)}.refresh_items_search_content(v_drink_id);
    END IF;
    IF TG_OP = 'UPDATE' THEN
        v_drink_id := {key_expr_old};
        IF v_drink_id IS NOT NULL THEN
            PERFORM {q(SCHEMA)}.refresh_items_search_content(v_drink_id);
        END IF;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS {q(trig_name)} ON {q(SCHEMA)}.{q(src)};
CREATE TRIGGER {q(trig_name)}
AFTER INSERT OR UPDATE OR DELETE ON {q(SCHEMA)}.{q(src)}
FOR EACH ROW EXECUTE FUNCTION {q(SCHEMA)}.{q(func_name)}();
""")
    return out


def main():
    engine = create_engine(DB_URL)
    fk_graph, text_cols = load_catalog(engine)

    # sanity
    if ROOT_TABLE not in fk_graph and not any(
        fk["parent"] == ROOT_TABLE for fks in fk_graph.values() for fk in fks
    ):
        # ROOT может не иметь исходящих FK — это нормально
        pass

    descendants = bfs_descendants(fk_graph, ROOT_TABLE)
    print(f"ROOT={ROOT_TABLE}, потомков: {len(descendants)}")
    for c in descendants:
        print(f"  - {c}")
    print()

    sql_parts = []
    sql_parts.append(build_refresh_function(fk_graph, text_cols))
    sql_parts.extend(build_triggers(fk_graph))

    sql = "\n".join(sql_parts)
    print(sql)

    # опционально: применить
    APPLY = os.getenv("APPLY", "0") == "1"
    if APPLY:
        with engine.begin() as conn:
            for stmt in sql.split(";\n"):
                stmt = stmt.strip()
                if not stmt:
                    continue
                conn.execute(text(stmt))
        print("-- Применено.")


if __name__ == "__main__":
    main()
