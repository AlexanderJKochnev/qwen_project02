# app.core.utils.alchemy_utils.py
import copy
import json
import re
from enum import Enum
from pathlib import Path
from typing import (Any, AsyncGenerator,
                    Dict,
                    Iterator,
                    List,
                    Optional,
                    Set,
                    Tuple,
                    Type,
                    TypeVar,
                    Union,
)

from fastapi import Query
from loguru import logger  # noqa: F401
from pydantic import BaseModel, create_model, Field
from sqlalchemy import (
    and_,
    Column,
    ColumnElement,
    func,
    inspect,
    inspect as sa_inspect,
    literal_column,
    null,
    or_,
    Result,
    Select,
    select,
    Text,
    text,
    Unicode,
    UnicodeText,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, MapperProperty
from sqlalchemy.orm.attributes import InstrumentedAttribute, QueryableAttribute
from sqlalchemy.types import Enum, String

from app.core.config.project_config import get_path_to_root
from app.core.models.base_model import Base
from app.core.types import ModelType
from app.core.utils.common_utils import camel_to_enum, clean_string, enum_to_camel

function = {1: or_, 2: and_}


def text_columns1(model, exclude=()) -> List[Column]:
    """
    Безопасно возвращает список Column-объектов модели,
    которые относятся к текстовым типам данных.
    """
    result = [
        c
        for c in sa_inspect(model).columns
        if (isinstance(c.type, String) or isinstance(c.type, Enum))
        and c.key not in exclude
    ]
    return result


def text_columns(model, exclude=()) -> List[Column]:
    insp = sa_inspect(model)
    if hasattr(insp, "selectable"):
        # AliasedClass: колонки алиасированной таблицы (i.image_path, i.image_id, ...)
        cols = list(insp.selectable.c)
    else:
        # обычный класс: колонки маппера
        cols = list(insp.columns)
    return [
        c
        for c in cols
        if (isinstance(c.type, String) or isinstance(c.type, Enum))
        and c.key not in exclude
    ]


def concat_row_columns(model, sep=" ", exclude=()) -> Column | None:
    """
    1. Слияние колонок в ОДНОЙ строке (горизонтальное).
    Использует CONCAT_WS для объединения всех текстовых полей текущей записи.
    """
    columns = text_columns(model, exclude=exclude)
    if not columns:
        # raise ValueError(f"У модели {model.__name__} не найдено текстовых колонок.")
        # Если вам нужен NULL, замените на: return null()
        return null()
        # return literal_column("''")
    sanitized_columns = [func.nullif(c, "") for c in columns]
    return func.concat_ws(sep, *sanitized_columns)
    # return func.concat_ws(sep, *columns)


def aggregate_rows_to_string(
    model, row_sep=" ", group_sep="\n", order_by=None, exclude=()
):
    """
    2. Слияние строк с агрегацией (вертикальное).
    Сначала склеивает колонки каждой строки через CONCAT_WS,
    а затем объединяет получившиеся строки разных записей через STRING_AGG.
    """
    # Шаг 1: Получаем выражение для склейки полей одной строки
    row_concat_expr = concat_row_columns(model, sep=row_sep, exclude=exclude)

    # Шаг 2: Оборачиваем в string_agg для агрегации полей между несколькими строками
    agg_expr = func.string_agg(row_concat_expr, group_sep)

    # Шаг 3: Добавляем сортировку внутри string_agg, если она передана
    if order_by is not None:
        agg_expr = agg_expr.within_group(order_by)

    agg_expr = agg_expr.filter(row_concat_expr.is_not(None), row_concat_expr != "")

    return agg_expr


def get_sql_search(query, search_str: str, limit: int = 100, offset: int = 0) -> Tuple:
    """
    raw sql for the deep search in text 'Name' fields
    return for select id and selec for total count
    """
    raw_sql = str(
        query.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"render_postcompile_parameters": True},
        )
    )
    # logger.warning(raw_sql)
    # 2. Парсим колонки между SELECT и FROM
    select_part = raw_sql[len("SELECT ") : raw_sql.find("FROM")].strip()
    from_part = raw_sql[raw_sql.find("FROM") :].strip()

    # Разбиваем колонки по запятой и ищем те, где есть 'name' (без учета регистра)
    all_columns = [col.strip().split(" AS ")[0] for col in select_part.split(",")]
    name_cols = [col for col in all_columns if "name" in col.lower()]

    # 3. Строим условие WHERE
    search_val = f"'%{search_str}%'"
    # Соединяем все найденные колонки через OR
    where_clause = " OR ".join([f"{col} ILIKE {search_val}" for col in name_cols])

    # Определяем главную таблицу (первое слово после FROM)
    main_table = from_part.split()[1]

    # РЕЗУЛЬТАТ 1: Запрос на ID (с пагинацией)
    # id_sql = f"SELECT DISTINCT {main_table}.id {from_part} WHERE {where_clause} LIMIT {limit} OFFSET {offset}"
    id_sql = f"SELECT DISTINCT {main_table}.id {from_part} WHERE {where_clause}"
    if limit:
        id_sql = f"{id_sql} LIMIT {limit}"
    if offset:
        id_sql = f"{id_sql} OFFSET {offset}"

    # РЕЗУЛЬТАТ 2: Запрос на Общее количество
    count_sql = (
        f"SELECT COUNT(DISTINCT {main_table}.id) {from_part} WHERE {where_clause}"
    )
    # logger.critical(text(id_sql))
    return text(id_sql), text(count_sql)


def get_field_by_name(
    name: str,
    model: Type[ModelType],
    suffix: str = None,
) -> Union[InstrumentedAttribute, None]:
    """
    получение столбца/поля sqlalchemy model по имени
    """
    if suffix:
        name = f"{name}{suffix}"
    return getattr(model, name)


def get_field_list(
    model: Type[DeclarativeBase], starts: tuple = None, ends: tuple = None
):
    """
    возвращает список полей sqlalchemy model
    starts -список префиксов полей
    ends - список суффиксов
    """
    valid_columns = {col for col in inspect(model).columns}
    relationships = {rel for rel in inspect(model).relationships}
    valid_fields = valid_columns | relationships
    result: list = []
    if starts:
        start = [col.key for col in valid_fields if col.key.startswith(starts)]
        result.extend(start)
    if ends:
        finish = [col.key for col in valid_fields if col.key.endswith(ends)]
        result.extend(finish)
    res = [getattr(model, name) for name in result]
    return res


def exclude_field_list(model: Type[DeclarativeBase], fields_exc: tuple):
    """
    возвращает список полей sqlalchemy model
    за исключением указанных в fields_exc
    """
    valid_columns = {col for col in inspect(model).columns}
    relationships = {rel for rel in inspect(model).relationships}
    valid_fields = valid_columns | relationships
    filtered = [col.key for col in valid_fields if col.key not in fields_exc]
    res = [getattr(model, name) for name in filtered]
    return res


def get_sqlalchemy_fields(
    model: Type[DeclarativeBase],
    exclude_list: List[str] = None,
    default_exclude: Union[List[str], None] = None,
) -> Dict[str, ColumnElement]:
    """
    получение списка полей модели sqlalchemy
    :param model:   model
    :param exclude_list: список полей для исключения
    :param default_exclude: список полей для исключеня по умолчанию.
    варианты названий полей:
    name - полное совпадение
    *name - endswith
    name* - startswith
    *name* - in
    """
    if default_exclude is None:
        default_exclude = ["updated_at", "created_at"]
    if exclude_list:
        default_exclude.extend(exclude_list)
        default_exclude = tuple(set(default_exclude))
    ex_equal = tuple(name for name in default_exclude if "*" not in name)
    ex_in = tuple(
        name[1:-1]
        for name in default_exclude
        if name.endswith("*") and name.startswith("*")
    )
    ex_start = tuple(
        name[:-1]
        for name in default_exclude
        if name.endswith("*") and not name.startswith("*")
    )
    ex_end = tuple(
        name[1:]
        for name in default_exclude
        if name.startswith("*") and not name.endswith("*")
    )

    mapper = inspect(model).columns
    if ex_equal:
        mapper = {col for col in mapper if col.name not in ex_equal}
        # print(ex_equal, [col.name for col in mapper])
    if ex_start:
        mapper = {
            col
            for col in mapper
            for start in ex_start
            if not col.name.startswith(start)
        }
        # print(ex_start, [col.name for col in mapper])
    if ex_end:
        mapper = {
            col for col in mapper for ends in ex_end if not col.name.endswith(ends)
        }
        # print(ex_end, [col.name for col in mapper])
    if ex_in:
        mapper = {col for col in mapper for mids in ex_in if mids not in col.name}
        # print(ex_in, [col.name for col in mapper])
    return {col.name: col for col in mapper}


class SearchType(str, Enum):
    EXACT = "exact"
    LIKE = "like"


def get_lang_prefix(lang: str) -> str:
    """
    конвертирует 2-х буквенный признак языка в prefix
    ru -> '_ru'
    en -> ''    # это язык по умолчанию
    использовать для унификации
    """
    return f"_{lang}" if lang != "en" else ""


async def mass_delete(query: Query, batch: int, session: AsyncSession):
    """
    Удаляет любое большое количество записей с применением ORM-логики
    :param query: запрос на выборку записей которые следует удалить, должен содержать первичный ключ
    :type query:
    :param batch: количество записей в пакете
    :type batch:  int
    :param session: асинхронная сессия
    :type session: AsyncSession
    :return: количество удаленных записей
    :rtype:
    """
    result = await session.scalars(query).yield_per(batch)
    icount = 0
    for obj in result:
        await session.delete(obj)
        icount += 1
    await session.commit()
    return icount


def model_to_dict(obj, seen=None):
    """
    удалиьт - есть встроенный методж
    преобразует sqlalchemy instance в словарь
    foreign filed with lazy load преобразует во вложенные словари любой губины
    """
    if seen is None:
        seen = set()
    if obj is None:
        return None

    obj_id = f"{obj.__class__.__name__}_{id(obj)}"
    if obj_id in seen:
        return None  # защита от циклов
    seen.add(obj_id)

    result = {}
    for key in obj.__dict__.keys():
        if key.startswith("_"):
            continue
        value = getattr(obj, key)
        if isinstance(value, list):
            result[key] = [model_to_dict(item, seen) for item in value]
        elif hasattr(value, "__table__"):  # ORM-объект
            result[key] = model_to_dict(value, seen)
        else:
            result[key] = value
    return result


def get_models() -> Iterator[ModelType]:
    """
    возвращеет генератор списка зарегистрированных sqlalchemy моделей
    (получать имя через .__name__)
    МАГИЯ - ВЫЗОВ СТРОКИ НАПРЯМУЮ ГДЕ ЛИБО НЕ ДАЙТ РЕЗУЛЬТАТА - ТОЛЬКО ЧЕРЕЗ get_models
    """
    return (
        cls
        for cls in Base.registry._class_registry.values()
        if isinstance(cls, type) and hasattr(cls, "__table__")
    )


def get_models_with_columns(localized_field: tuple | list) -> Dict[ModelType, tuple]:
    """
    возвращеет генератор списка зарегистрированных sqlalchemy моделей
    (получать имя через .__name__)
    ЛЮТАЯ МАГИЯ - ВЫЗОВ СТРОКИ НАПРЯМУЮ ГДЕ ЛИБО НЕ ДАЙТ РЕЗУЛЬТАТА - ТОЛЬКО ЧЕРЕЗ get_models_with_columns
    """
    return {
        cls: columns
        for cls in Base.registry._class_registry.values()
        if isinstance(cls, type) and hasattr(cls, "__table__")
        # Сначала собираем кортеж колонок, и если он не пустой (len > 0), добавляем в словарь
        if (
            columns := tuple(
                column.name
                for column in cls.__table__.columns
                if column.name in localized_field
            )
        )
    }


def get_model_by_tablename(tablename: str):
    # Получаем Table объект
    table = Base.metadata.tables.get(tablename)
    if table is None:
        return None
    # Ищем класс, который маппится на эту таблицу
    for mapper in Base.registry.mappers:
        if mapper.local_table is table:
            return mapper.class_
    return None


def parse_unique_violation(error_msg: str) -> Optional[Tuple[str, str]]:
    """
    Парсит сообщение об ошибке уникальности и извлекает:
    - название поля (constraint)
    - значение, которое вызвало конфликт

    Пример:
    Input: 'duplicate key value violates unique constraint "ix_foods_name"
            DETAIL: Key (name)=(Game (venison)) already exists.'
    Output: ('name', 'Game (venison)')
    """
    # Паттерны для извлечения информации
    patterns = [
        # Для PostgreSQL
        r"Key \((.+?)\)=\((.+?)\) already exists",
        r'duplicate key value violates unique constraint ".+?"\s+DETAIL:\s+Key \((.+?)\)=\((.+?)\)',
        # Для других СУБД
        r"UNIQUE constraint failed: (.+?)\.(.+?)",
        r"Duplicate entry \'(.+?)\' for key \'(.+?)\'",
    ]

    for pattern in patterns:
        match = re.search(pattern, error_msg, re.IGNORECASE)
        if match:
            if len(match.groups()) == 2:
                group1 = match.group(1).split(", ")
                group2 = match.group(2).split(", ")
                group2 = [int(a) if a.isnumeric() else a for a in group2]
                return dict(zip(group1, group2))

    return None


def parse_unique_violation2(error_msg: str) -> dict:
    """
    Парсит сообщение об ошибке уникальности и извлекает:
    - название поля (constraint)
    - значение, которое вызвало конфликт

    Пример:
    Input: 'duplicate key value violates unique constraint "ix_foods_name"
            DETAIL: Key (name)=(Game (venison)) already exists.'
    Output: ('name', 'Game (venison)')
    """
    tmp = error_msg.split("DETAIL:  Key ", 1)
    tmp = tmp[1].split("already exists")
    result = tmp[0]
    if "=" in result:
        key, val = result.split("=")
        key = key.strip()[1:-1]
        val = val.strip()[1:-1]
        key = [a.strip() for a in key.split(",")]
        val = re.sub(r"\(([^)]*)\)", replace_commas_in_parentheses, val)
        val = [a.strip().replace("@", ",") for a in val.split(",", len(key))]
        val = [int(a) if a.isnumeric() else a for a in val]
        if all((key, val)):
            return dict(zip(key, val))


def create_search_model(model_class: Type) -> Type[BaseModel]:
    """
    Динамически создает Pydantic модель поиска на основе SQLAlchemy модели
    """
    fields = {}

    # Получаем текстовые поля из модели
    for column in model_class.__table__.columns:
        # print(f'{column}, {column.type}')
        if isinstance(column.type, (String, Text, Unicode, UnicodeText)):
            field_name = column.name
            fields[field_name] = (
                Optional[str],
                Field(None, description=f"Поиск по полю '{field_name}'"),
            )
    if not fields:
        raise ValueError(f"Модель {model_class.__name__} не содержит текстовых полей")

    # Создаем динамическую модель
    model_name = f"{model_class.__name__}SearchRequest"
    return create_model(model_name, **fields, __base__=BaseModel)


# Пример использования:
# UserSearchRequest = create_search_model(User)
# ProductSearchRequest = create_search_model(Product)


def build_search_condition(
    field: Union[Column, MapperProperty, QueryableAttribute],
    search_value: str,
    **kwargs,
):
    """
    Построение условия поиска по текстовым полям
    :param field: поле sqlalchemy модели
    :type field:  Column, MapperProperty, QueryableAttribute
    :param search_value: поисковая строка
    :type search_value:  str
    :param kwargs:       tba
    :type kwargs:        tba
    :return:             condition
    :rtype:              условие поиска field == value
    """
    search_type = kwargs.get("search_type", SearchType.LIKE)
    case_sensitive = kwargs.get("case_sensitive", False)
    if search_type == SearchType.EXACT:  # точный поиск
        if case_sensitive:
            return field == search_value
        else:
            return func.lower(field) == func.lower(search_value)
    elif search_type == SearchType.LIKE:  # like поиск
        if case_sensitive:
            return field.ilike(f"%{search_value}%")
        else:
            return field.ilike(f"%{search_value}%")

    raise TypeError(
        f"Неподдерживаемый тип поиска: {search_type}. "
        f"\nИспользуйте один из поддерживаемых типов: {', '.join([t.value for t in SearchType])}"
    )


def create_search_conditions(
    model: ModelType, search_str: str, func: int = 1, **kwargs
) -> List:
    """генератор условия для поиска
    ищет во всех текстовых полях sqlalchemy модели
    условия см **kwargs  для build_search_condition (по умолчанию LIKE non-casesensitive
    func:  or_, and_
    """
    try:
        search_model = create_search_model(model)
        conditions = []
        for key in search_model.model_fields.keys():
            field = getattr(model, key)
            condition = build_search_condition(field, search_str, **kwargs)
            conditions.append(condition)
        return function.get(func)(*conditions)
    except Exception as e:
        print(f"create_search_conditions: {e}")


def create_search_conditions2(
    model: ModelType, search: Union[str, dict], func: int = 1, **kwargs
) -> List:
    """
    принимает словарь {field_name: search_value} или строку - возвращает условия поиска
    :param model:   sqlalchemy model
    :type model:
    :param dict_conditions: {field_name: search_value, ...}
    :type dict_conditions:  dict
    :param kwargs:
    :type kwargs:
    :return:
    :rtype:
    """
    try:
        conditions = []
        if isinstance(search, str):
            search_model = create_search_model(model)
            for key in search_model.model_fields.keys():
                field = getattr(model, key)
                condition = build_search_condition(field, search, **kwargs)
                conditions.append(condition)
        else:
            for key, val in search.items():
                field = getattr(model, key)
                condition = build_search_condition(field, val, **kwargs)
                conditions.append(condition)
        return function.get(func)(*conditions)
    except Exception as e:
        print(f"create_search_conditions: {e}")


def create_enum_conditions(
    model: ModelType, search: str, field_name: str = None, **kwargs
):
    """
    условие для фильтрации на входе строка в формате enum. ищет в полях field, title, name
    до первого существующего поля
    :param model:   sqlalchemy model
    :type model:
    :param search:  поисковая строка
    :type search:   str
    :param field:   поле в котором искать
    :type field:    str
    :param func:    1 or, 2 and
    :type func:     int
    :return:        search condition
    :rtype:
    """
    fields = ["title", "name"]
    if field_name:
        fields.insert(0, field_name)
    field = None
    for fname in fields:
        field = getattr(model, fname, None)
        if field:
            break
    if not field:
        return None
    search = enum_to_camel(search)
    condition = build_search_condition(field, search, **kwargs)
    return condition


class JsonConverter:
    def __init__(self, filename: Union[str, Path] = "data.json"):
        # языковые уровни в корне
        self.languages: dict = {"english": "", "russian": "_ru", "francaise": "_fr"}
        # это не переводится и разносится по языкам без перевода
        self.sinle_lang: list = ["age", "alc", "vol", "count"]
        # эти поля игнорируются
        self.exclude_list: list = [
            "index",
            "isHidden",
            "uid",
            "imageTimestamp",
        ]  # 'count']
        # это подкатегории вина оставляем
        self.subcategory_list: list = [
            "red",
            "white",
            "rose",
            "port",
            "sparkling",
        ]  # это вино

        self.data: dict = self.json_reader(filename)
        self.json_preprocessing()
        self.json_list(self.data)  # преобразует в плоский словарь
        self.fields_list = self.get_key_values(
            self.data
        )  # словарь поле: (набор значений)
        self.json_postpocessing()

    def __call__(self, *args, **kwargs):
        return self.json_itemization()
        # return self.data

    def transform_pairings(self, data):
        result = {"name": data["name"], "foods": []}

        pairing_en = data.get("pairing", [])
        pairing_ru = data.get("pairing_ru", [])

        # Объединяем списки попарно
        for en, ru in zip(pairing_en, pairing_ru):
            result["foods"].append({"name": en, "name_ru": ru})
        return result

    def is_hashable(self, obj):
        try:
            hash(obj)
            return True
        except TypeError:
            return False

    def camelcase(self, input) -> str:
        if input:
            input = input.replace("_", " ")
            return " ".join((a.title() for a in input.split(" ")))
        else:
            return input

    def extract_float_advanced(self, text):
        """Продвинутое извлечение чисел с разными форматами"""
        # Поддерживает: 123.45, -42.5, 1,234.56, 1.234,56 (европейский формат)
        patterns = [
            r"-?\d{1,3}(?:,\d{3})*\.\d+",  # 1,234.56
            r"-?\d{1,3}(?:\.\d{3})*,\d+",  # 1.234,56 (европейский)
            r"-?\d+\.\d+",  # 123.45
            r"-?\d+",  # 123
        ]

        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                number_str = match.group()
                # Заменяем запятые на точки для европейского формата
                if "," in number_str and "." in number_str:
                    number_str = number_str.replace(".", "").replace(",", ".")
                elif "," in number_str and number_str.count(",") == 1:
                    # Если одна запятая, возможно это десятичный разделитель
                    number_str = number_str.replace(",", ".")
                try:
                    return float(number_str)
                except ValueError:
                    continue

        return None

    def robust_string_to_list(self, input_string: str) -> List[str]:
        """
        Надежная версия обработки строки в список (pairing)
        """
        if not input_string or not input_string.strip():
            return tuple()

        # Удаляем лишние пробелы
        input_string = input_string.strip()

        # Обрабатываем множественные запятые
        input_string = re.sub(r",+", ",", input_string)

        # Временное хранилище для скобочных конструкций
        protected = {}

        # Заменяем запятые внутри скобок на специальный маркер
        def protect_commas(match):
            protected_id = f"@@@PROTECTED_{len(protected)}@@@"
            protected[protected_id] = match.group(0)
            return protected_id

        # Маскируем содержимое скобок
        protected_string = re.sub(r"\([^)]+\)", protect_commas, input_string)

        # Разделяем по запятым
        parts = [part.strip() for part in protected_string.split(",") if part.strip()]

        # Восстанавливаем скобочные конструкции
        result = []
        for part in parts:
            for protected_id, original in protected.items():
                part = part.replace(protected_id, original)

            # Убираем точки в конце
            part = re.sub(r"\.+$", "", part)

            # Приводим к правильному регистру
            if part:
                part = part[0].upper() + part[1:].lower() if part[0].isalpha() else part

            result.append(part)

        return tuple(result)

    def parse_varietal_string_clean(
        self, varietal_str: str, key_name: str = "varietal"
    ) -> List[Dict[str, Optional[float]]]:
        """
        Версия с максимальной очисткой специальных символов.
        """
        # Удаляем все не-ASCII символы кроме букв, цифр и пробелов
        cleaned_str = re.sub(r"[^\w\s\d%,.-]", "", varietal_str.strip())
        cleaned_str = re.sub(r"\.$", "", cleaned_str)

        if not cleaned_str:
            return []

        # Разделяем по запятым
        parts = [part.strip() for part in cleaned_str.split(",") if part.strip()]

        result = []
        total_percentage = 0
        components_without_percentage = []

        for part in parts:
            # Ищем процент в конце
            percentage_match = re.search(r"(\d+(?:\.\d+)?)\s*%$", part)

            if percentage_match:
                percentage = float(percentage_match.group(1))
                varietal_name = re.sub(r"\s*\d+(?:\.\d+)?\s*%$", "", part).strip()
                total_percentage += percentage
            else:
                percentage = None
                varietal_name = part.strip()

            # Обработка диапазонов
            if " to " in varietal_name or "-" in varietal_name:
                range_match = re.search(r"(\d+)\s*(?:to|-)\s*(\d+)", varietal_name)
                if range_match:
                    min_val = float(range_match.group(1))
                    max_val = float(range_match.group(2))
                    percentage = (min_val + max_val) / 2
                    varietal_name = re.sub(
                        r"\s*\d+\s*(?:to|-)\s*\d+\s*%?", "", varietal_name
                    ).strip()

            # Финальная очистка названия
            varietal_name = re.sub(r"^\s+|\s+$", "", varietal_name)

            if not varietal_name:
                continue

            if percentage is None:
                components_without_percentage.append(varietal_name)
            else:
                result.append({key_name: varietal_name, "percentage": percentage})

        # Обработка компонентов без процентов
        if components_without_percentage:
            if total_percentage < 100 and components_without_percentage:
                remaining_percentage = 100 - total_percentage
                per_component = remaining_percentage / len(
                    components_without_percentage
                )

                for varietal_name in components_without_percentage:
                    result.append(
                        {key_name: varietal_name, "percentage": per_component}
                    )
            else:
                for varietal_name in components_without_percentage:
                    result.append({key_name: varietal_name, "percentage": None})

        # Если один элемент без процента - 100%
        if len(result) == 1 and result[0]["percentage"] is None:
            result[0]["percentage"] = 100.0

        return result

    def json_reader(self, filename: Union[str, Path]) -> dict:
        """читает json file"""
        try:
            if isinstance(filename, str):
                source = get_path_to_root(filename)
            else:
                source = filename

            if source.exists():
                with open(source) as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return self.input_validate(data)
        except Exception as e:
            print(f"Json_reader error: {e}")
            return None

    def input_validate(self, data: dict) -> dict:
        """валидирует полученный словарь. убирает root item если есть"""
        if isinstance(data, dict):
            result = data.get("items")
            if all((result, isinstance(result, dict))):
                return result
        return data

    def json_list(self, data: dict) -> dict:
        """проходит по верхнему уровню словаря"""
        try:
            for key, val in data.items():
                data[key] = self.json_flattern(val)
            return True
        except Exception as e:
            print(f"json_list.error: {e}")
            return False

    def json_flattern(self, data: dict, lang: str = "") -> dict:
        """превращает словарь в плоский"""
        result: dict = {}
        for key, val in data.items():
            if isinstance(val, dict):
                lang = self.languages.get(key, "")
                result.update(self.json_flattern(val, lang))
            else:
                result[f"{key}{lang}"] = val
        return result

    def get_keys(self, data: dict) -> list:
        """список ключей"""
        return sorted(
            list(set(sum((list(val.keys()) for key, val in data.items()), [])))
        )

    def pretty_print(self, data: dict):
        return json.dumps(data, indent=2, ensure_ascii=False)

    def get_summary(self, flat_data: dict) -> dict:
        result = {key: val for key, val in flat_data.items()}
        return result

    def json_preprocessing(self) -> dict:
        """
        1. удаляет данные по ключам из exclude_list
        2. удляет интернациональные данные из russian
        """
        for key, val in self.data.items():
            for item in self.sinle_lang:
                val["russian"].pop(item, None)
            for item in self.exclude_list:
                val["russian"].pop(item, None)
                val["english"].pop(item, None)
                val.pop(item, None)

    def get_key_values(self, data1: dict) -> dict:
        # result: dict = {}
        data = copy.deepcopy(data1)
        for key, val in data.items():
            self.data[key]["image_path"] = f"{key}.png"
            if isinstance(val, dict):
                for k2, v2 in val.items():
                    if k2 == "category" and v2 in self.subcategory_list:
                        k2 = "subcategory"
                        self.data[key]["category"] = "Wine"
                        self.data[key][k2] = v2
                    if k2 in ["type", "type_ru"]:
                        self.data[key].pop(k2)
                        k2 = k2.replace("type", "subcategory")
                        self.data[key][k2] = v2.strip(".")
                    if k2 in ["madeOf", "madeOf_ru"]:
                        k3, k2 = k2, k2.lower()
                        self.data[key][k2] = self.data[key].pop(k3)
                    if v2:
                        v2 = self.field_processing(k2, v2)
                        if k2 in ["region", "region_ru"]:
                            if "," in v2:
                                region, subregion = v2.split(",", 1)
                                self.data[key][k2] = region.strip()
                                self.data[key][f"sub{k2}"] = subregion.strip()
                            else:  # if no subregion add subregion none
                                self.data[key][k2] = v2
                                # self.data[key][f'sub{k2}'] = None
                        else:
                            self.data[key][k2] = v2  # !
            for subkey in ["subregion", "subregion_ru", "subcategory"]:
                self.data[key][subkey] = self.data[key].get(subkey, None)
            # for k1 in ['title', 'subtitle']:
            #    x = self.data[key].pop(f'{k1}_ru', None)
            #    if self.data[key][k1] != x:
            #        self.data[key][f'{k1}_native'] = x
        return

    def field_processing(self, key: str, val: str):
        """Преобразование значений"""
        match key:
            case "alc":
                result = self.extract_float_advanced(val)
            case "pairing" | "pairing_ru":
                result = self.robust_string_to_list(val)
            case "vol":
                result = float(val.rstrip(" l"))
            case "varietal":
                result = self.parse_varietal_string_clean(val, "name")
            case "varietal_ru":
                result = self.parse_varietal_string_clean(val, "name_ru")
            case "subcategory" | "subcategory_ru":
                result = val.rstrip(".")
            case "title" | "title_ru" | "subtitle" | "subtitle_ru":
                result = clean_string(val.rstrip("."))
            case "description" | "description_ru":
                result = clean_string(val)
            case "age":
                result = val.rstrip(".")

            case _:
                result = val
        return result

    def json_postpocessing(self):
        data = copy.deepcopy(self.data)
        category: dict = {}
        subregion: dict = {}
        country: dict = {}
        region: dict = {}
        subcategory = {}
        """
        pairing_en = []
        pairing_ru = []
        foods = []
        varietals_en = []
        varietals_ru = []
        varietals = []"""
        for key, val in data.items():
            subregion["name"] = self.camelcase(self.data[key].pop("subregion", None))
            subregion["name_ru"] = self.camelcase(
                self.data[key].pop("subregion_ru", None)
            )
            region["name"] = self.camelcase(self.data[key].pop("region", None))
            region["name_ru"] = self.camelcase(self.data[key].pop("region_ru", None))
            country["name"] = self.camelcase(self.data[key].pop("country", None))
            country["name_ru"] = self.camelcase(self.data[key].pop("country_ru", None))
            region["country"] = country
            subregion["region"] = region
            self.data[key]["subregion"] = subregion

            subcategory["name"] = self.camelcase(
                self.data[key].pop("subcategory", None)
            )
            subcategory["name_ru"] = self.camelcase(
                self.data[key].pop("subcategory_ru", None)
            )
            category["name"] = self.camelcase(self.data[key].pop("category", None))
            category["name_ru"] = self.camelcase(
                self.data[key].pop("category_ru", None)
            )
            subcategory["category"] = category
            self.data[key]["subcategory"] = subcategory
            # pairing -> foods
            pairing_en = self.data[key].pop("pairing", [])
            pairing_ru = self.data[key].pop("pairing_ru", [])
            foods = []
            for en, ru in zip(pairing_en, pairing_ru):
                foods.append({"name": en, "name_ru": ru})
            if foods:
                self.data[key]["foods"] = foods
            # varietals
            varietals = []
            varietals_en = data[key].pop("varietal", [])
            varietals_ru = data[key].pop("varietal_ru", [])

            # Проверим, что списки одной длины
            if len(varietals_en) != len(varietals_ru):
                raise ValueError(
                    "Списки 'varietal' и 'varietal_ru' " "должны быть одинаковой длины"
                )

            for item_en, item_ru in zip(varietals_en, varietals_ru):
                # Проверка: проценты должны совпадать (по смыслу)
                # if item_en["percentage"] != item_ru["percentage"]:
                #     raise ValueError(f"Проценты не совпадают: "
                #                      f"{item_en} vs {item_ru}")

                merged_item = {
                    "varietal": {
                        "name": self.camelcase(item_en["name"]),
                        "name_ru": self.camelcase(item_ru["name_ru"]),
                    },
                    "percentage": item_en.get("percentage"),
                }
                varietals.append(merged_item)
            if varietals:
                self.data[key]["varietals"] = varietals
            category: dict = {}
            subregion: dict = {}
            country: dict = {}
            region: dict = {}
            subcategory = {}

    def json_itemization(self):
        """
        готовит словарь для Item
        поднимает на верхний уровень vol, count, image_path
        :return:
        :rtype:
        """
        data: dict = {}  # copy.deepcopy(self.data)
        for key, val in self.data.items():
            data[key] = {}
            for item in ["vol", "count", "image_path"]:
                data[key][item] = val.pop(item, None)
                data[key]["drink"] = val
                data[key]["drink"].pop("varietal", None)
                data[key]["drink"].pop("varietal_ru", None)
        return data


def replace_commas_in_parentheses(match, rep: str = "@"):
    # match.group(1) — содержимое внутри скобок
    inner = match.group(1)
    # Заменяем запятые на '@' только внутри скобок
    inner_replaced = inner.replace(",", "@")
    # Возвращаем скобки с изменённым содержимым
    return f"({inner_replaced})"


def field_naming(model: TypeVar, suffix: str = "_id") -> str:
    """
    по модели строим имя поля foreign key для этой модели Drink -> drink_id
    :param model:
    :param suffix:
    :return:
    """
    name = model.__name__
    return f"{name.lower()}{suffix}"


def get_id_field(model: TypeVar, supermodel: TypeVar, suffix: str = "_id"):
    """
    получаем значение foreign_id поля модели
    :param model:       model
    :param supermodel:  parent model
    :param suffix:
    :return:
    :rtype:
    """
    return getattr(model, field_naming(supermodel))


def has_column(model: ModelType, col_name: str) -> bool:
    """
    проверяет наличие колонки в sqlalchemy модели
    по имени колонки
    """
    mapper = inspect(model).mapper
    return col_name in mapper.column_attrs


def formatted_query(
    query: str, patt: int = 1, sign: int = 30, operand: str = "&"
) -> str:
    """
    1. преобразует поисковое выражение в строку для полнотекстового поиска:
       удаляет служебные символы (patt=2) или служебные символы и цифры (patt=1)
    2. если длина оставшейся фразы менее <sign> % возвращает None (удаленные символы значимая часть запроса
       искать по btree (медленно)
    разделяет слова разделителяими (operand):
    & - AND
    | - OR
    ! - NOT
    <-> - FOLLOWED BY (слова следуют друг за другом в указанном порядке
    """
    pattern = {1: r"[A-Za-zА-Яа-яЁё]+", 2: r"\w+"}  # только буквы  # только цифры
    words = re.findall(pattern.get(patt), query)

    clean_len = sum(len(w) for w in words)
    original_len = len(query) - query.count(" ")

    if clean_len * 100 < original_len * sign:
        return None
    if words:
        jointer = f" {operand} "
        return jointer.join([f"{word}:*" for word in words])
    return None


def level_up(source: dict, key: str, rename: Set[str] = ["id"]) -> dict:
    """
    поднятие словаря key на верхний уровень
    с переименовением ключей из list
    """
    target = source.pop(key, None)
    if not isinstance(target, dict):
        return source
    if rename:
        for k in rename:
            # Проверка 'in target' быстрее, чем 'in target.keys()'
            if k in target:
                # Берем значение старого ключа и удаляем его, записываем в новый
                target[f"{key}_{k}"] = target.pop(k)
        # 3. Слияние (в CPython реализовано на C, очень быстро)
    source.update(target)
    return source


def get_multilang(obj: dict, base_key: str, languages: Union[list, tuple, set]) -> str:
    """
    выбор перевода: сначала текущий lang, потом остальные из кортежа
    base_key - имя поля без суффикса
    languages - список суффиксов языковых
    """
    if not obj:
        return ""
    for lng in languages:
        val = obj.get(f"{base_key}{lng}")
        if val:
            return val
    return ""


def transform(source: dict, languages: Union[List, Tuple], default_image: str) -> dict:
    """
    languages - суффиксы языковые отсортированные
    """
    d = source.get("drink", {})
    subcat = d.get("subcategory", {})
    cat = subcat.get("category", {})
    prod = d.get("producer", {})
    image = source.get("seaweed_fids", (default_image, None))
    # ptitle = prod.get("producertitle", {})
    classification = d.get("classification", {})
    vintageconfig = d.get("vintageconfig", {})
    designation = d.get("designation", {})

    # Навигация по географии (с защитой от None)
    site = d.get("site") or {}
    subreg = site.get("subregion") or {}
    reg = subreg.get("region") or {}
    country = reg.get("country") or {}
    # составные
    if alcv := d.get("alc"):
        alc = f"{alcv}"
    else:
        alc = None
    keys = (
        "id",
        "vol",
        "count",
        "image_id",
        "alc",
        "title",
        "subtitle",
        "description",
        "country",
        "region",
        "subregion",
        "site",
        "category",
        "subcategory",
        "varietal",
        "pairing",
        "source",
        "first_vintage",
        "last_vintage",
        "display_name",
        "producer",
        "anno",
        "classification",
        "vintageconfig",
        "designation",
    )
    values = (
        source.get("id"),
        source.get("vol"),
        source.get("count"),
        image[0],  # source.get("image_id"),
        alc,
        get_multilang(d, "title", languages),
        get_multilang(d, "subtitle", languages),
        get_multilang(d, "description", languages),
        get_multilang(country, "name", languages),
        get_multilang(reg, "name", languages),
        get_multilang(subreg, "name", languages),
        get_multilang(site, "name", languages),
        get_multilang(cat, "name", languages),
        get_multilang(subcat, "name", languages),
        [
            f"{get_multilang(va.get('varietal', {}), 'name', languages)} {va.get('percentage', 0)} %"
            for va in d.get("varietal_associations", [])
        ],
        [
            get_multilang(fa.get("food", {}), "name", languages)
            for fa in d.get("food_associations", [])
        ],
        d.get("source", {}).get("name"),
        d.get("first_vintage"),
        d.get("last_vintage"),
        d.get("display_name"),
        (
            f'{get_multilang(prod.get('producertitle'), "name", languages)} '
            f'{get_multilang(prod, "name", languages)}'.strip()
            if prod
            else None
        ),
        d.get("anno"),
        get_multilang(classification, "name", languages),
        get_multilang(vintageconfig, "name", languages),
        get_multilang(designation, "name", languages),
    )
    return {key: val for key, val in zip(keys, values) if val}


def transform_list_view(
    source: dict, languages: Union[List, Tuple], default_image: str
) -> dict:
    """
    languages - суффиксы языковые отсортированные
    """
    d = source.get("drink", {})
    subcat = d.get("subcategory", {})
    cat = subcat.get("category", {})
    image = source.get("seaweed_fids") or (None, default_image)
    # Навигация по географии (с защитой от None)
    site = d.get("site") or {}
    subreg = site.get("subregion") or {}
    reg = subreg.get("region") or {}
    country = reg.get("country") or {}
    keys = ("id", "vol", "image_id", "title", "category", "country")
    values = (
        source.get("id"),
        source.get("vol"),
        image[1],  # source.get("image_id"),
        get_multilang(d, "title", languages),
        get_multilang(cat, "name", languages),
        get_multilang(country, "name", languages),
    )
    return {key: val for key, val in zip(keys, values) if val}


def transform_api_list_view(
    source: dict, def_lang: str, languages: Union[List, Tuple], default_image: str
) -> dict:
    """
    трансформация для api
    languages = {'', '_ru', ...}
    """
    d = source.get("drink", {})
    subcat = d.get("subcategory", {})
    cat = subcat.get("category", {})
    image = source.get("seaweed_fids") or (None, default_image)
    category, subcat = api_mapping(cat, subcat)

    prod = d.get("producer", {})
    # ptitle = prod.get("producertitle", {})
    # classification = d.get("classification", {})
    # vintageconfig = d.get("vintageconfig", {})
    designation = d.get("designation", {})
    anno = d.get("anno", "")

    # Навигация по географии (с защитой от None)
    site = d.get("site") or {}
    subreg = site.get("subregion") or {}
    reg = subreg.get("region") or {}
    country = reg.get("country") or {}

    if alcv := d.get("alc"):
        alc = f"{alcv}"
    else:
        alc = None
    vol = source.get("vol", None)

    keys = ("id", "vol", "image_id", "changed_at", "category", "country")
    vals = (
        source.get("id"),
        vol,
        image[1],  # source.get("image_id"),
        source.get("updated_at"),
        category,
        camel_to_enum(country.get("name")),
    )
    main = {key: val for key, val in zip(keys, vals) if val}
    lang_keys = (
        "alc",
        "vol",
        "title",
        "subtitle",
        "description",
        "region",
        "recommendation",
        "madeof",
        "producer",
        "type",
        "varietal",
        "pairing",
    )
    for n, lang in enumerate(languages):
        languages1 = languages[:]
        languages1.pop(n)
        languages1.insert(0, lang)
        # logger.success(f'{n=}, {lang=}, {languages1=}, {languages=}')
        des = get_multilang(designation, "name", languages1)
        if not des:
            des = ""
        lang_vals = (
            alc,
            vol,
            f'{get_multilang(d, "title", languages1).replace(des or "", "").replace(anno or "", "")} '
            f'{anno or ""} {des or ""}'.strip(),
            get_multilang(d, "subtitle", languages1),
            get_multilang(d, "description", languages1),
            f'{get_multilang(reg, "name", languages1)}. '
            f'{get_multilang(subreg, "name", languages1)}. '
            f'{get_multilang(site, "name", languages1)}'.strip(),
            get_multilang(d, "recommendation", languages1),
            get_multilang(d, "madeof", languages1),
            (
                f'{get_multilang(prod.get('producertitle'), "name", languages1)} '
                f'{get_multilang(prod, "name", languages1)}'.strip()
                if prod
                else None
            ),
            f'{get_multilang(subcat, "name", languages1)}' if subcat else None,
            [
                f"{get_multilang(va.get('varietal', {}), 'name', languages1)} {va.get('percentage', 0)} %"
                for va in d.get("varietal_associations", [])
            ],
            [
                get_multilang(fa.get("food", {}), "name", languages1)
                for fa in d.get("food_associations", [])
            ],
        )
        tmp = {key: val for key, val in zip(lang_keys, lang_vals) if val}
        lng = def_lang if lang == "" else lang[1:]
        main[lng] = tmp
    return main


def api_mapping(cat_dict: dict, subcat_dict: dict) -> tuple:
    """
    RETURN MAPPED CATEGORY & TYPE
    """
    x = cat_dict.get("name")
    y = subcat_dict.get("name")
    if x == "Wine":
        x, subcat_dict = y, {}
    elif x == "Brandy" and y == "Cognac":
        x, subcat_dict = y, {}
    elif x == "Brandy" and y != "Cognac":
        x = "other"
    elif x == "Fortified Wine":
        x = "port"
    return camel_to_enum(x), subcat_dict


def get_sql_from_query(stmt):
    """
    Преобразует SQLAlchemy запрос в строку SQL для non-ORM
    sql_query = get_sql_from_query(stmt
    logger.info(f"Executing SQL: {sql_query}")
    Выполняем
    result = await session.execute(text(sql_query))
    """
    compiled = stmt.compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    )
    return str(compiled)


async def get_count(stmt: Select, session: AsyncSession) -> int:
    "получение кол-ва записей"
    count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
    response = await session.execute(count_stmt)
    return response.scalar_one()


def build_conditions(model, filters_dict: dict) -> list:
    """
    получает на входе:
    filters = {
        "status": "active",          # status = 'active'
        "age__gt": 18,               # age > 18
        "bonus__ge": 100,            # bonus >= 100
        "deleted_at__isnull": True,  # deleted_at IS NULL
        "email__isnull": False,      # email IS NOT NULL
        "role__in": ["admin", "mod"] # role IN ('admin', 'mod')
        }
    возвращает списков условйи для распаковки в where
    select(Item).where(build_conditions(Items, filters_dict))

    """
    conditions = []
    for key, value in filters_dict.items():
        if "__" in key:
            field_name, op = key.rsplit("__", 1)
        else:
            field_name, op = key, "eq"

        column = getattr(model, field_name)

        if op == "eq":
            conditions.append(column == value)
        elif op == "gt":
            conditions.append(column > value)
        elif op == "ge":
            conditions.append(column >= value)
        elif op == "lt":
            conditions.append(column < value)
        elif op == "le":
            conditions.append(column <= value)
        elif op == "in":
            conditions.append(column.in_(value))
        elif op == "isnull":
            # Если True -> IS NULL, если False -> IS NOT NULL
            conditions.append(column.is_(None) if value else column.is_not(None))

    return conditions


async def fetch_chunk(
    model, session, last_id: int, q: Select, chunk_size: int, filter: dict = None
) -> Result:
    """
    запрос данных из PG чанками
    q - select со всеми фильтрами
    сдвиг не по offset а по last_id
    возвращает Result
    ЗАТЕМ в зависимости от содержанея select можно преобраовать в
    преобразовать в список кортежей (если select содержит несколько полей) data.all()
    преобразовать в список словарей data.mapping.all()
    """

    if last_id is not None:
        q: Select = q.where(model.id > last_id)
    if filter is not None:
        # применяем фильтр если он есть
        q = q.where(*build_conditions(model, filter))
    q = q.order_by(model.id).limit(chunk_size)
    """
        compiled_pg = q.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
        logger.critical(str(compiled_pg))
    """
    return await session.execute(q)  # объект Result


async def fetch_chunk_stream(
    model, session, last_id: int, q: Select, chunk_size: int = 100, filter: dict = None
) -> AsyncGenerator[list[Any], None]:
    """
    ТОЖЕ САОМЕ ЧТО И fetch_chaunk но через stream - меньше расход памяти
    запрос данных из PG чанками
    q - select со всеми фильтрами
    сдвиг не по offset а по last_id
    возвращает Result
    ЗАТЕМ в зависимости от содержанея select можно преобраовать в
    преобразовать в список кортежей (если select содержит несколько полей) data.all()
    преобразовать в список словарей data.mapping.all()
    """

    if last_id is not None:
        q: Select = q.where(model.id > last_id)
    if filter is not None:
        # применяем фильтр если он есть
        q = q.where(*build_conditions(model, filter))
    q = q.order_by(model.id).execution_options(yield_per=chunk_size)
    """
        compiled_pg = q.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
        logger.critical(str(compiled_pg))
    """
    # return await session.execute(q)  # объект Result
    result = await session.stream_scalars(q)
    # возвращает нарезанные списки
    async for chunk in result.partitions(chunk_size):
        yield list(chunk)
    """
    # мелко шинкует и выдает по одному значению
    async for item_id in result:
        yield item_id
    """
