# app.core.utils.vector_tmp_fill.py
"""
заполнение поля search_content
n = await fill_search_content(
            session,
            root_cls=Item,
            vector_table=Vector_tmp,
            schema_cls=ItemReadRelation,
            batch_size=3000,
            pause=0.05,
        )
        print("updated:", n)
"""

# vector_fill.py
from __future__ import annotations

import asyncio
from typing import Any, Union, get_args, get_origin

from pydantic import BaseModel
from sqlalchemy import and_, func, select, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

# ---------------------------------------------------------------------------
# 1. Плоский список текстовых путей из Pydantic-схемы
# ---------------------------------------------------------------------------


def collect_text_paths(
    model: type[BaseModel],
    prefix: str = "",
) -> list[tuple[str, str]]:
    """
    Возвращает список (model_path, field_name).

    model_path:
      ""                       -> корневая модель
      "drink"                  -> Drink
      "drink.source"           -> Source
      "drink.food_associations[]" -> DrinkFood (элемент коллекции)
    """
    out: list[tuple[str, str]] = []

    for name, field in model.model_fields.items():
        ann = field.annotation

        if get_origin(ann) is Union:
            args = [a for a in get_args(ann) if a is not type(None)]
            if len(args) == 1:
                ann = args[0]

        if ann is str:
            out.append((prefix.rstrip("."), name))
            continue

        if isinstance(ann, type) and issubclass(ann, BaseModel):
            out.extend(collect_text_paths(ann, prefix=f"{prefix}{name}."))
            continue

        if get_origin(ann) is list:
            args = get_args(ann)
            if args and isinstance(args[0], type) and issubclass(args[0], BaseModel):
                out.extend(collect_text_paths(args[0], prefix=f"{prefix}{name}[]."))

    return out


# ---------------------------------------------------------------------------
# 2. Разбор путей: скалярные связи и коллекции
# ---------------------------------------------------------------------------


def split_paths(
    text_paths: list[tuple[str, str]],
) -> tuple[
    dict[str, list[str]],  # scalar: {model_path: [fields]}
    dict[str, list[str]],  # collection: {collection_path: [fields на этом уровне]}
    dict[
        str, list[tuple[str, str]]
    ],  # nested inside collection: {collection_path: [(rel, field)]}
]:
    """
    scalar: {"": [...], "drink": [...], "drink.source": [...]}
    collection_direct: {"drink.food_associations": ["drink_id", ...]}  (поля DrinkFood)
    collection_nested: {"drink.food_associations": [("food", "name"), ...]}
    """
    scalar: dict[str, list[str]] = {}
    coll_direct: dict[str, list[str]] = {}
    coll_nested: dict[str, list[tuple[str, str]]] = {}

    for model_path, field_name in text_paths:
        if "[]" not in model_path:
            scalar.setdefault(model_path, []).append(field_name)
            continue

        # model_path = "drink.food_associations[]" или "drink.food_associations[].food"
        head, _, tail = model_path.partition("[].")
        coll_path = head  # "drink.food_associations"

        if tail:
            # вложенная модель внутри элемента коллекции: tail = "food" | "food.x"
            rel_name, _, _rest = tail.partition(".")
            coll_nested.setdefault(coll_path, []).append((rel_name, field_name))
        else:
            coll_direct.setdefault(coll_path, []).append(field_name)

    return scalar, coll_direct, coll_nested


# ---------------------------------------------------------------------------
# 3. Построение алиасов и джойнов строго по путям схемы
# ---------------------------------------------------------------------------


def _resolve_model_paths(
    root_cls: type,
    scalar_paths: dict[str, list[str]],
) -> dict[str, Any]:
    """
    Для каждого model_path вида "drink.source" создаёт алиас,
    проходя по ORM-relationship по одному сегменту за раз.
    Возвращает {model_path: alias}.
    """
    aliases: dict[str, Any] = {"": aliased(root_cls, name="i")}
    root_mapper = sa_inspect(root_cls)

    # Сортируем пути, чтобы родитель всегда обрабатывался до ребёнка
    ordered = sorted(scalar_paths.keys(), key=lambda p: (p.count("."), p))
    for path in ordered:
        if path == "":
            continue
        parent_path, _, rel_name = path.rpartition(".")
        parent_alias = aliases[parent_path]
        parent_cls = sa_inspect(parent_alias).mapper.class_
        rel = sa_inspect(parent_cls).relationships[rel_name]
        child_cls = rel.mapper.class_
        aliases[path] = aliased(child_cls, name="t_" + path.replace(".", "_"))

    return aliases


def _build_join_chain(aliases: dict[str, Any]) -> Any:
    """
    Строит outerjoin-цепочку по алиасам в порядке вложенности.
    """
    chain = aliases[""]
    ordered = sorted(
        (p for p in aliases if p),
        key=lambda p: (p.count("."), p),
    )
    for path in ordered:
        parent_path, _, rel_name = path.rpartition(".")
        rel_attr = getattr(aliases[parent_path], rel_name)
        chain = chain.outerjoin(aliases[path], rel_attr)
    return chain


# ---------------------------------------------------------------------------
# 4. Коррелированный string_agg для коллекции
# ---------------------------------------------------------------------------


def _build_collection_agg(
    coll_path: str,
    direct_fields: list[str],
    nested_fields: list[tuple[str, str]],
    aliases: dict[str, Any],
    fk_map: dict[str, str],
) -> Any | None:
    """
    Строит string_agg(...) как скалярный подзапрос.

    coll_path:   "drink.food_associations"
    fk_map:      {"drink.food_associations": "drink_id"} — имя FK-колонки
                 в дочерней модели, ссылающейся на PK родителя.
    """
    parent_path, _, rel_name = coll_path.rpartition(".")
    parent_alias = aliases[parent_path]  # должен уже быть в aliases
    parent_cls = sa_inspect(parent_alias).mapper.class_
    rel = sa_inspect(parent_cls).relationships[rel_name]
    child_cls = rel.mapper.class_

    child_alias = aliased(child_cls, name="agg_" + coll_path.replace(".", "_"))

    # Алиасы вложенных моделей внутри элемента коллекции
    nested_aliases: dict[str, Any] = {}
    chain = child_alias
    for rel_name_nested, _field in nested_fields:
        if rel_name_nested in nested_aliases:
            continue
        nested_cls = sa_inspect(child_cls).relationships[rel_name_nested].mapper.class_
        na = aliased(
            nested_cls,
            name="agg_" + coll_path.replace(".", "_") + "_" + rel_name_nested,
        )
        nested_aliases[rel_name_nested] = na
        chain = chain.outerjoin(na, getattr(child_alias, rel_name_nested))

    exprs: list[Any] = []
    for f in direct_fields:
        exprs.append(getattr(child_alias, f))
    for rel_name_nested, f in nested_fields:
        exprs.append(getattr(nested_aliases[rel_name_nested], f))

    if not exprs:
        return None

    fk_name = fk_map[coll_path]
    parent_pk = sa_inspect(parent_cls).mapper.primary_key[0]

    subq = (
        select(func.string_agg(func.concat_ws(" ", *exprs), " "))
        .select_from(chain)
        .where(getattr(child_alias, fk_name) == getattr(parent_alias, parent_pk.key))
        .correlate(parent_alias)
        .scalar_subquery()
    )
    return subq.label("agg_" + coll_path.replace(".", "_"))


# ---------------------------------------------------------------------------
# 5. Батчевый UPDATE ... FROM (SELECT ...)
# ---------------------------------------------------------------------------


def build_batch_stmt(
    *,
    root_cls: type,
    vector_table: type,
    text_paths: list[tuple[str, str]],
    fk_map: dict[str, str],
    last_id: int,
    batch_size: int,
    tbl_name: str = "items",
):
    scalar, coll_direct, coll_nested = split_paths(text_paths)

    # Все model_path, встречающиеся в коллекциях, должны быть
    # доступны как алиасы для корреляции.
    # Добавляем их в scalar, чтобы _resolve_model_paths их создал.
    for coll_path in set(coll_direct) | set(coll_nested):
        parent_path = coll_path.rpartition(".")[0]
        scalar.setdefault(parent_path, [])

    aliases = _resolve_model_paths(root_cls, scalar)
    join_chain = _build_join_chain(aliases)

    exprs: list[Any] = []
    for path, fields in scalar.items():
        alias = aliases[path]
        for f in fields:
            exprs.append(getattr(alias, f))

    for coll_path in set(coll_direct) | set(coll_nested):
        agg = _build_collection_agg(
            coll_path,
            coll_direct.get(coll_path, []),
            coll_nested.get(coll_path, []),
            aliases,
            fk_map,
        )
        if agg is not None:
            exprs.append(agg)

    full_text = func.concat_ws(" ", *exprs).label("full_text")

    src = (
        select(aliases[""].id, full_text)
        .select_from(join_chain)
        .where(aliases[""].id > last_id)
        .order_by(aliases[""].id)
        .limit(batch_size)
    )

    stmt = (
        update(vector_table)
        .where(
            and_(
                vector_table.id == src.c.id,
                vector_table.tbl == tbl_name,
                vector_table.search_content.is_(None),
            )
        )
        .values(search_content=src.c.full_text)
        .returning(vector_table.id)
    )
    return stmt


# ---------------------------------------------------------------------------
# 6. Основной цикл
# ---------------------------------------------------------------------------


async def fill_search_content(
    session: AsyncSession,
    *,
    root_cls: type,
    vector_table: type,
    schema_cls: type[BaseModel],
    fk_map: dict[str, str],
    batch_size: int = 3000,
    pause: float = 0.05,
) -> int:
    """
    fk_map — единственная ручная настройка: для каждой коллекции
    (в схеме она выглядит как list[...]) укажите FK-колонку дочерней
    таблицы, ссылающуюся на PK родителя.

    Пример:
        fk_map = {
            "drink.food_associations": "drink_id",
            "drink.varietal_associations": "drink_id",
        }
    """
    text_paths = collect_text_paths(schema_cls)
    total = 0
    last_id = 0

    while True:
        stmt = build_batch_stmt(
            root_cls=root_cls,
            vector_table=vector_table,
            text_paths=text_paths,
            fk_map=fk_map,
            last_id=last_id,
            batch_size=batch_size,
        )
        result = await session.execute(stmt)
        ids = list(result.scalars().all())
        await session.commit()

        if not ids:
            break

        total += len(ids)
        last_id = max(ids)
        await asyncio.sleep(pause)

    return total
