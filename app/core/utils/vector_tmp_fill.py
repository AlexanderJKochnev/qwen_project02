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

from __future__ import annotations

import asyncio
from typing import Any, Iterable, Union, get_args, get_origin

from pydantic import BaseModel
from sqlalchemy import (
    and_,
    func,
    literal,
    select,
    Select,
    update,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import RelationshipProperty, aliased

from app.core.models.vector_tmp import Vector_tmp
from app.core.utils.common_utils import jprint

# Импортируйте ваши модели и схему:
# from models import Item, Drink, Food, DrinkFood, Vector_tmp, ...
# from schemas import ItemReadRelation


# ---------------------------------------------------------------------------
# 1. Извлечение текстовых полей из Pydantic-схемы
# ---------------------------------------------------------------------------


def collect_text_fields(
    model: type[BaseModel],
    prefix: str = "",
) -> dict[str, list[str]]:
    """
    Возвращает {dotted_path_до_модели: [имена_str_полей]}.

    - ""            -> поля корневой модели (Item)
    - "drink"       -> поля Drink
    - "drink.source"-> поля Source
    - "drink.food_associations[]" -> поля DrinkFood (элементы коллекции)
    """
    result: dict[str, list[str]] = {}
    text_fields: list[str] = []

    for name, field in model.model_fields.items():
        ann = field.annotation

        # Optional[X] -> X
        if get_origin(ann) is Union:
            non_none = [a for a in get_args(ann) if a is not type(None)]
            if len(non_none) == 1:
                ann = non_none[0]

        # str
        if ann is str:
            text_fields.append(name)
            continue

        # Вложенная модель
        if isinstance(ann, type) and issubclass(ann, BaseModel):
            result.update(collect_text_fields(ann, prefix=f"{prefix}{name}."))
            continue

        # list[Model]
        if get_origin(ann) is list:
            args = get_args(ann)
            if args and isinstance(args[0], type) and issubclass(args[0], BaseModel):
                result.update(collect_text_fields(args[0], prefix=f"{prefix}{name}[]."))

    if text_fields:
        key = prefix.rstrip(".")
        result.setdefault(key, []).extend(text_fields)

    return result


# ---------------------------------------------------------------------------
# 2. Построение плана JOIN по ORM-связям
# ---------------------------------------------------------------------------


def build_join_plan(root_cls: type) -> list[tuple[str, type, bool]]:
    """
    Обходит все relationship от root_cls.

    Возвращает список (dotted_path, target_class, uselist).
    """
    plan: list[tuple[str, type, bool]] = []
    seen: set[str] = set()

    def walk(model_cls: type, prefix: str) -> None:
        mapper = sa_inspect(model_cls)
        for rel in mapper.relationships:
            if not isinstance(rel, RelationshipProperty):
                continue
            path = f"{prefix}{rel.key}" if not prefix else f"{prefix}.{rel.key}"
            if path not in seen:
                seen.add(path)
                plan.append((path, rel.mapper.class_, bool(rel.uselist)))
            walk(rel.mapper.class_, f"{path}.")

    walk(root_cls, "")
    return plan


def split_plan(
    plan: list[tuple[str, type, bool]],
    text_map: dict[str, list[str]],
) -> tuple[
    list[tuple[str, type]],  # scalar paths (JOIN)
    list[tuple[str, type, str]],  # aggregate paths (path, cls, parent_path)
]:
    """
    Разделяет план на:
    - скалярные связи (нужны LEFT JOIN), у которых в text_map есть поля;
    - коллекции (нужны string_agg-подзапросы), у которых в text_map есть
      поля хотя бы на этом или более глубоком уровне.

    Для коллекций также возвращает родительский путь (без последнего сегмента),
    чтобы понять, по какому алиасу коррелировать.
    """
    scalar_paths: list[tuple[str, type]] = []
    aggregate_paths: list[tuple[str, type, str]] = []

    # какие ORM-пути нужны хотя бы одной текстовой колонке
    needed: set[str] = set()
    for schema_path in text_map:
        # срезаем хвост [] и разбиваем
        clean = schema_path.replace("[]", "")
        if not clean:
            continue
        parts = clean.split(".")
        for i in range(1, len(parts) + 1):
            needed.add(".".join(parts[:i]))

    for path, cls, uselist in plan:
        if path not in needed:
            continue
        if uselist:
            parent = path.rsplit(".", 1)[0] if "." in path else ""
            aggregate_paths.append((path, cls, parent))
        else:
            scalar_paths.append((path, cls))

    return scalar_paths, aggregate_paths


# ---------------------------------------------------------------------------
# 3. Построение батчевого UPDATE ... FROM
# ---------------------------------------------------------------------------


def _make_aliases(
    root_cls: type,
    scalar_paths: list[tuple[str, type]],
) -> dict[str, Any]:
    aliases: dict[str, Any] = {"": aliased(root_cls, name="i")}
    for path, cls in scalar_paths:
        aliases[path] = aliased(cls, name="t_" + path.replace(".", "_"))
    return aliases


def _build_join_chain(
    aliases: dict[str, Any],
    scalar_paths: list[tuple[str, type]],
) -> Any:
    chain = aliases[""]
    for path, _cls in scalar_paths:
        parent_path = path.rsplit(".", 1)[0] if "." in path else ""
        rel_attr = getattr(aliases[parent_path], path.rsplit(".", 1)[-1])
        chain = chain.outerjoin(aliases[path], rel_attr)
    return chain


def _build_aggregate_subquery(
    aggregate_path: tuple[str, type, str],
    aliases: dict[str, Any],
    text_map: dict[str, list[str]],
) -> Any:
    """
    Строит коррелированный string_agg-подзапрос для коллекции.

    Предполагается, что у родительского алиаса есть relationship
    с именем коллекции, и у элементов коллекции есть текстовые поля
    (или путь глубже: food_associations[].food).
    """
    path, child_cls, parent_path = aggregate_path
    parent_alias = aliases[parent_path]
    rel_name = path.rsplit(".", 1)[-1]
    rel_attr = getattr(parent_alias, rel_name)

    child_alias = aliased(child_cls, name="agg_" + path.replace(".", "_"))

    # поля самой дочерней модели (элементов коллекции)
    direct_fields = text_map.get(f"{path}[]", [])

    # поля вложенных моделей внутри элементов: food_associations[].food
    nested_text_maps: dict[str, list[str]] = {}
    for schema_path, fields in text_map.items():
        marker = f"{path}[]."
        if schema_path.startswith(marker):
            nested_rel = schema_path[len(marker) :].split(".")[0]
            nested_text_maps.setdefault(nested_rel, []).extend(fields)

    # алиасы и джойны для вложенных моделей элементов коллекции
    nested_aliases: dict[str, Any] = {"": child_alias}
    nested_chain = child_alias
    for nested_rel, _ in nested_text_maps.items():
        nested_cls = sa_inspect(child_cls).relationships[nested_rel].mapper.class_
        na = aliased(
            nested_cls,
            name="agg_" + path.replace(".", "_") + "_" + nested_rel,
        )
        nested_aliases[nested_rel] = na
        nested_chain = nested_chain.outerjoin(na, getattr(child_alias, nested_rel))

    exprs: list[Any] = []
    for f in direct_fields:
        exprs.append(getattr(child_alias, f))
    for nested_rel, fields in nested_text_maps.items():
        for f in fields:
            exprs.append(getattr(nested_aliases[nested_rel], f))

    if not exprs:
        return None

    subq = (
        select(
            func.string_agg(
                func.concat_ws(" ", *exprs),
                " ",
            )
        )
        .select_from(nested_chain)
        .where(child_alias.id.isnot(None))  # placeholder, заменим ниже
        .correlate(parent_alias)
    )

    # Корреляция: фильтруем по родительскому id.
    # Атрибут коллекции связывается через relationship — используем
    # первичный ключ родителя и FK дочерней модели.
    child_pk = sa_inspect(child_cls).primary_key[0]
    parent_pk = sa_inspect(parent_alias).primary_key[0]
    fk_cols = (
        [
            fk.parent
            for fk in sa_inspect(child_cls).mapper.columns[child_pk.key].foreign_keys
            if fk.column.table is sa_inspect(parent_alias).mapper.tables[0]
        ]
        if child_pk.foreign_keys
        else []
    )

    if fk_cols:
        subq = subq.where(fk_cols[0] == parent_pk)
    else:
        # fallback: через relationship-атрибут (SQLAlchemy сделает это сам
        # в коррелированном контексте, если указать .where(rel_attr.any(...)))
        raise RuntimeError(
            f"Не удалось определить FK для корреляции {path}. "
            "Добавьте явную корреляцию в _build_aggregate_subquery."
        )

    subq = subq.correlate(parent_alias).scalar_subquery()
    return subq.label(f"agg_{path.replace('.', '_')}")


def build_batch_stmt(
    *,
    root_cls: type,
    vector_table: type,
    text_map: dict[str, list[str]],
    scalar_paths: list[tuple[str, type]],
    aggregate_paths: list[tuple[str, type, str]],
    last_id: int,
    batch_size: int,
    tbl_name: str = "items",
):
    """
    Возвращает (stmt, src):
      stmt — UPDATE ... FROM (src) WHERE ...
      src  — SELECT id, full_text ... LIMIT :batch_size
    stmt.returning(vector_table.id) даст список обработанных id.
    """
    aliases = _make_aliases(root_cls, scalar_paths)
    join_chain = _build_join_chain(aliases, scalar_paths)

    text_exprs: list[Any] = []
    for path, fields in text_map.items():
        if "[]" in path:
            continue  # коллекции обрабатываем отдельно
        alias = aliases.get(path)
        if alias is None:
            # путь не входит в scalar_paths (например, корень ""),
            # но alias[""] всегда есть
            continue
        for f in fields:
            text_exprs.append(getattr(alias, f))

    for agg in aggregate_paths:
        sub = _build_aggregate_subquery(agg, aliases, text_map)
        if sub is not None:
            text_exprs.append(sub)

    full_text = func.concat_ws(" ", *text_exprs).label("full_text")

    src = (
        select(aliases[""].id, full_text)
        .select_from(join_chain)
        .where(aliases[""].id > literal(last_id))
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

    return stmt, src


# ---------------------------------------------------------------------------
# 4. Основной цикл
# ---------------------------------------------------------------------------


async def fill_search_content(
    session: AsyncSession,
    *,
    root_cls: type,
    vector_table: type,
    schema_cls: type[BaseModel],
    batch_size: int = 3000,
    pause: float = 0.05,
) -> int:
    """
    Пакетно заполняет vector_tmp.search_content текстом из items и связей.

    Критерий отбора: vector_tmp.search_content IS NULL.

    Возвращает общее количество обновлённых строк.
    """
    model = Vector_tmp
    query: Select = select(model.id).where(
        model.vector_status == "p", model.search_source.is_(None)
    )
    response = await session.execute(query)
    result = response.scalars().all()
    # jprint(result)
    # return 1

    text_map = collect_text_fields(schema_cls)
    plan = build_join_plan(root_cls)
    scalar_paths, aggregate_paths = split_plan(plan, text_map)

    total = 0
    last_id = 0

    while True:
        stmt, _src = build_batch_stmt(
            root_cls=root_cls,
            vector_table=vector_table,
            text_map=text_map,
            scalar_paths=scalar_paths,
            aggregate_paths=aggregate_paths,
            last_id=last_id,
            batch_size=batch_size,
        )
        from sqlalchemy.dialects import postgresql

        print(
            stmt.compile(
                dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
            )
        )
        return 1
        result = await session.execute(stmt)
        ids: list[int] = list(result.scalars().all())
        await session.commit()

        if not ids:
            break

        total += len(ids)
        last_id = max(ids)

        # если батч короче — возможно, дальше пусто (но не гарантированно
        # из-за пропусков в id); продолжаем, пока не получим пустой ответ.
        await asyncio.sleep(pause)

    return total
