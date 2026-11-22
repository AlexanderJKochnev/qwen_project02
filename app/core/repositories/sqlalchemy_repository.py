# app.core.repositories.sqlalchemy_repository
"""
sqlalchemy repository
ВНИМАНИЕ !!!
ДЛЯ СПРАВОЧНИКОВ С ДОЧЕРНИМИ СПРАВОЧНИКАМИ С СОСТАВНЫМИ ИНДЕКСАМИ:
Добавляет дефолтные записи в дочерние таблицы (add=True) или удаляет (add=False)
get_related_model_instances
"""

import asyncio
import re
from abc import ABCMeta
from datetime import datetime, timezone
from typing import (
    Any,
    Dict,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
    Type,
    Union,
)

import httpx
from fastapi import HTTPException  # NOQA: F401
from loguru import logger
from sqlalchemy import (
    and_,
    bindparam,
    Column,
    column,
    ColumnElement,
    DateTime,
    delete,
    desc,
    func,
    Index,
    insert,
    inspect,
    literal,
    literal_column,
    or_,
    Row,
    RowMapping,
    select,
    Select,
    text,
    update,
    values,
)
from sqlalchemy.dialects import postgresql  # NOQA: F401
from sqlalchemy.dialects.postgresql import Insert, insert as pg_insert
from sqlalchemy.engine import ScalarResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, InstrumentedAttribute, load_only
from sqlalchemy.sql.dml import ReturningInsert, Update

from app.core.config.database.db_async import db_manager
from app.core.config.database.sparse_client import sparse_client
from app.core.config.project_config import settings
from app.core.exceptions import AppBaseException, BulkUpdateError
from app.core.models.base_model import get_model_by_name
from app.core.models.mixins import (
    DynamicCompositeUniqueMixin,
    UniqueNormalizedNameMixin,
)
from app.core.models.vector_tmp import Vector_tmp, VectorSparseTmp
from app.core.repositories.chunk_repository import ChunkRepository
from app.core.repositories.search_unaccent_repository import SearchRepositoryMixin
from app.core.types import ModelType

# from sqlalchemy.sql.elements import ColumnElement
from app.core.utils.alchemy_utils import (
    build_conditions,
    fetch_chunk,
    get_count,
    get_field_list,
    get_sql_search,
    print_raw,
)
from app.core.utils.project_config_utils import tbl_name
from app.core.utils.pydantic_utils import get_repo
from app.core.utils.reindexation import extract_text_ultra_fast
from app.service_registry import get_child, register_repo

# длина списка поисковой выдачи
search_site = min(settings.PAGE_DEFAULT, 20)


class RepositoryMeta(ABCMeta):

    def __new__(cls, name, bases, attrs):
        new_class = super().__new__(cls, name, bases, attrs)
        # Регистрируем сам класс, а не его экземпляр
        if not attrs.get("__abstract__", False):
            key = name.lower().replace("repository", "")
            register_repo(key, new_class)
            # cls._registry[key] = new_class  # ← Сохраняем класс!
        return new_class


class Repository(ChunkRepository, metaclass=RepositoryMeta):
    __abstract__ = True
    model: Union[ModelType, UniqueNormalizedNameMixin, DynamicCompositeUniqueMixin]
    chunk: int = settings.PG_CHUNK
    # колонки исключенный из текстового индекса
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
    TEXT_TYPES = ("text", "character varying", "character")

    @staticmethod
    def get_related_model(model):
        """
        статический метод - модель передавать обязательно
        получение связанной модели. актуально для всех моделей кроме Item, Drink
        """
        related_model_name = get_child(model)
        if not related_model_name:
            return None
        child_model_name: str = get_child(model)
        if not child_model_name:
            return None
        return get_model_by_name(child_model_name.capitalize())

    @classmethod
    async def get_related_model_instances(
        cls, id: int, session: AsyncSession, add: bool = True
    ) -> List[ModelType] | None:
        """
        получение связанных завписей из related model
        для каждой модели имеющей child model и составной индекс id, child_id
        при добавлении новой записи в child model добавляется запись parent_id: id, name: None
        НЕ ТРОГАТЬ И НЕ ИЗМЕНИТЬ НИ ПРИ КАКИХ УСЛОВИЯХ!!!
        """
        model = cls.model
        related_model = cls.get_related_model(model)
        new_data_dict: dict = {}
        if not related_model:
            logger.info(f"{model.__name__} no more related model")
            return None
        related_repo: Type[Repository] = get_repo(related_model)
        foreign_key = f"{model.__name__.lower()}_id"
        if add:  # если вызов из метода create - пытаемся добавить:
            try:
                new_data_dict = {foreign_key: id, "name": None}
                new_data = related_model(**new_data_dict)
                result: Type[ModelType] = await related_repo.create(new_data, session)
                if result:
                    logger.success(
                        f"запись {result.id} успешно добавлена в {related_model.__name__}"
                    )
                return result
            except Exception as e:
                logger.error(
                    f"запись {new_data_dict} не добалена в таблицу {related_model.__name__}. Это не ошибка, "
                    f"{e}"
                )
        else:  # если вызов из метода delete - пытаемся удалить записи из связанных таблиц (а те в свою очередь из)
            filter = {foreign_key: id}
            stmt = select(related_model).filter_by(**filter)
            result: List[Type[ModelType]] = await cls.nonpagination(stmt, session)
            if result:
                for instance in result:
                    try:
                        await related_repo.delete(instance, session)
                    except Exception as e:
                        logger.error(
                            f"ошибка удаления записи {related_model.__name__} {instance.id}, {e}"
                        )
        return result

    @classmethod
    def get_conflict_targets_from_model(
        cls, index_name_start: str
    ) -> Union[List, Sequence]:
        """
        Находит индекс по имени в метаданных модели (в памяти Python)
        и извлекает готовые элементы для index_elements.
        """
        # 1. Получаем доступ к скомпилированной таблице модели
        table = cls.model.__table__

        # 2. Ищем индекс по имени во множестве table.indexes
        target_index: Index = next(
            (idx for idx in table.indexes if idx.name.startswith(index_name_start)),
            None,
        )
        if not target_index:
            raise ValueError(
                f"Индекс '{index_name_start}*' не найден в модели '{cls.model.__name__}'. "
                f"Проверьте правильность имени или __table_args__."
            )
        cleaned_elements = []

        for expr in target_index.expressions:
            # Компилируем выражение в строку, чтобы понять его тип
            compiled_expr = str(expr.compile(compile_kwargs={"literal_binds": True}))

            # Если это просто имя колонки (состоит только из букв, цифр и подчеркиваний)
            if re.match(r"^\w+$", compiled_expr):
                cleaned_elements.append(compiled_expr)
            else:
                # Если это функция (lower, unaccent), PostgreSQL требует обернуть ее в скобки: (функция)
                # Мы формируем text("(выражение)")
                cleaned_elements.append(text(f"({compiled_expr})"))
        return cleaned_elements

    @classmethod
    def get_filter(cls, data: dict) -> List:
        """
        создание фильтра по составным и функциональным индексам
        СОГЛАШЕНИЕ: индекс составной функционаьный состоит из
        1. Опционально - поля
        2. функции func.public.immutable_unaccent(func.lower(text("name"))) по полю 'name'
        """
        filter: list = []
        # 0.1. поиск имени простого поля из составного индекса
        if fk_field_name := getattr(cls.model, "__composite_fk_field__", None):
            field: Column = getattr(cls.model, fk_field_name)
            value = data.get(fk_field_name, None)
            if value is None:
                filter.append(field.is_(None))
            else:
                filter.append(field == value)
        # 0.2. создание фильтра по фунциональному индексу
        field: Column = getattr(cls.model, "name", None)
        if field:
            value: str | None = data.get("name", None)
            if value is None:
                filter.append(field.is_(None))
            else:
                filter.append(
                    func.public.immutable_unaccent(func.lower(field))
                    == func.public.immutable_unaccent(value.lower())
                )
        return filter

    @classmethod
    async def get_count(cls, query: Select, session: AsyncSession) -> int:
        """ПОДСЧЕТ ОБЩЕГО КОЛ-ВА ЗАПИСЕЙ В СЛОЖНЫХ ЗАПРОСАХ (С ФИЛЬТРАМИ)"""
        return (
            await session.execute(select(func.count()).select_from(query.subquery()))
        ).scalar()

    @classmethod
    def get_query(cls) -> Select:
        """
        Переопределяемый метод.
        Возвращает select() с полными selectinload.
        По умолчанию — без связей.
        """
        return select(cls.model)

    @classmethod
    def get_short_query(cls, fields: tuple = ("id", "name")):
        """
        Возвращает список модели только с нужными полями остальные None
        - использовать для list_view и вообще где только можно.
        для моделей с зависимостями - переопределить
        этот же метод используется в SearchRepositoryMixin
        """
        fields: List = get_field_list(cls.model, starts=fields)
        return select(cls.model).options(load_only(*fields))

    @classmethod
    def get_repr_query(cls):
        """
        запроc для загрузки relationships полей испольуемых в query
        по умолчанию без них
        select(model).options(selectinload(model.drinks))
        """
        return select(cls.model)

    @classmethod
    async def pagination(
        cls, stmt: Select, skip: int, limit: int, session: AsyncSession
    ):
        """
        получает запрос, сдвиг и размер страницы, сессию
        возвращает список instances и кол-во записей
        """
        # count_stmt = select(func.count()).select_from(stmt)
        # total = await session.scalar(count_stmt) or 0
        total = await cls.get_count(stmt, session)
        if total == 0:
            return None, total
        stmt = stmt.offset(skip).limit(limit)
        # compiled_pg = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
        result = await session.scalars(stmt)
        items = result.all()
        return items, total

    @classmethod
    async def nonpagination(
        cls, stmt: Select, session: AsyncSession
    ) -> List[Type[ModelType]]:
        """
        получает запрос
        возвращает список instances
        """
        result: ScalarResult = await session.scalars(stmt)
        return result.all()

    @classmethod
    async def get_one_or_none(
        cls, stmt: Select | Insert | Update | ReturningInsert, session: AsyncSession
    ) -> Union[Type[ModelType], None, str]:
        """
        получает запрос
        возвращает один instance или None
        """
        try:
            result = await session.execute(stmt)
            await session.flush()
            return result.scalar_one_or_none()
        except Exception as e:
            logger.error(f"def get_one_or_none. {e}")
            raise e

    @classmethod
    async def create(
        cls, obj: Type[ModelType], session: AsyncSession
    ) -> Type[ModelType]:
        """создание записи"""
        session.add(obj)
        await session.flush()
        await session.refresh(obj)
        id = obj.id
        logger.success(f"{cls.model.__name__} method create. {id=}")
        # добавляет нулевую зависимую запись в дочернюю таблицу если она есть
        await cls.get_related_model_instances(id, session)
        return obj

    @classmethod
    async def get_or_create(
        cls, data: dict, unique_fields: list, session: AsyncSession
    ) -> Tuple[Type[ModelType], bool]:
        """
        добавляет или находит элемент в базе данных
        """
        # 1. Пытаемся вставить запись. Если конфликт — ничего не делаем.
        index_elements = cls.get_conflict_targets_from_model("uq_")
        stmt = (
            pg_insert(cls.model)
            .values(**data)
            # .on_conflict_do_nothing(index_elements=unique_fields)
            .on_conflict_do_nothing(index_elements=index_elements)
            .returning(cls.model)
        )
        response: Type[ModelType] = await cls.get_one_or_none(stmt, session)
        if response is not None:  # запись добавлена
            id = response.id
            # добавляем дефолтное значение name = None в child таблицу
            await cls.get_related_model_instances(id, session)
            return response, True
        # 2. Если result — None, значит произошел конфликт.
        # 2.1. Ищем конфликтующую запись и возвращаем ее
        filter: list = cls.get_filter(data)
        smtp = select(cls.model).where(*filter)
        response = await cls.get_one_or_none(smtp, session)
        return response, False

    @classmethod
    async def bulk_create(cls, data: List[Dict], session: AsyncSession) -> dict:
        """быстрое массовое добавление записей из словаря
        обязательно должен быть список словарей, но если словари не соотвествуют схеме = метод упадет
        поэтому на сервис layer лучше валдидировать или иным способом обеспечить соответствие контракту
        data = [
            {"email": "user1@example.com", "username": "user1", "status": "active"},
            {"email": "user2@example.com", "username": "user2", "status": "pending"},
            {"email": "user3@example.com", "username": "user3", "status": "active"},
        ]
        возвращает {
                "total_records": int,
                "updated": int,
                "result": True}
        записей может быть слишком много и они обрушат паямть
        """
        try:
            chunk_size = cls.chunk
            model = cls.model
            if not data:
                logger.info("there is nothing to create")
                return {
                    "total_records": 0,
                    "created": 0,
                    "result": True,
                }
            total_items: int = len(data)  # кол-во записей для обновления
            total_updated: int = 0
            for i in range(0, total_items, chunk_size):
                chunk: List[dict] = data[i : i + chunk_size]
                for row in chunk:
                    row["updated_at"] = datetime.now()
                    row["created_at"] = datetime.now()
                result = await session.execute(insert(model), chunk)
                total_updated += len(chunk)
            await session.commit()
            return {
                "total_records": total_items,
                "updated": total_updated,
                "result": total_items == total_updated,
            }
        except Exception as e:
            logger.error(f"bulk_create.error: {e}")

    @classmethod
    async def bulk_update_old(cls, updates: List[Dict], session: AsyncSession) -> dict:
        """
        массовое обновление записей ORM
        updates:  список словарей поле: значение, обязательно должен содержать id
        model: обновляемая модель
        return: bool
        """
        try:
            chunk_size = cls.chunk
            model = cls.model
            if not updates:
                logger.info("there is nothing to update")
                return {
                    "total_records": 0,
                    "updated": 0,
                    "result": True,
                }
            total_items: int = len(updates)  # кол-во записей для обновления
            total_updated: int = 0
            for i in range(0, total_items, chunk_size):
                chunk: List[dict] = updates[i : i + chunk_size]

                for row in chunk:
                    row["updated_at"] = datetime.now()
                    result = await session.execute(update(model), chunk)
                    row_count = result.rowcount
                    total_updated += row_count
            await session.commit()
            return {
                "total_records": total_items,
                "updated": total_updated,
                "result": total_items == total_updated,
            }
        except Exception as e:
            raise BulkUpdateError(message=str(e)) from e

    @classmethod
    async def bulk_update(
        cls, updates: List[Dict], session: AsyncSession, **kwargs
    ) -> dict:
        """
        массовое обновление записей ORM
        updates:  список словарей поле: значение, обязательно должен содержать id
        session:
        kwargs:
        return: bool
        """
        chunk_size = cls.chunk
        model = kwargs.get("model") or cls.model
        # model = cls.model
        if not updates:
            logger.info("there is nothing to update")
            return {
                "total_records": 0,
                "updated": 0,
                "result": True,
            }
        total_items: int = len(updates)  # кол-во записей для обновления
        total_updated: int = 0
        # нарезаем список записей дл обновления на  чанки что бы не повесить систему
        current_datetime = datetime.now(timezone.utc)
        # id_param = bindparam("_id_where", key="id")
        # список полей исходных данных
        sample_item = updates[0]
        for i in range(0, total_items, chunk_size):
            chunk: List[dict] = updates[i : i + chunk_size]
            actual_len = len(chunk)
            # обновляем update_at
            for row in chunk:
                row["updated_at"] = current_datetime
            # 2. Собираем динамический словарь для .values()
            # Исключаем 'id', так как он идет в .where(), а не в .values()
            update_values = {
                getattr(model, key): bindparam(key)
                for key in sample_item.keys()
                if key != "id"
            }
            # 3. Формируем стейтмент
            stmt = (
                update(model)
                .where(model.id == bindparam("id_where"))
                # .where(model.id == bindparam("id"))  # 'id' всегда идентифицирует строку
                .values(update_values)  # Передаем динамический словарь
                .execution_options(synchronize_session=False)
            )
            # А чтобы база поняла, откуда брать 'id_where', мы быстро маппим ключ в генераторе.
            # Это не создает новые тяжелые словари, а просто подсовывает нужный ключ драйверу.
            prepared_chunk = [{**item, "id_where": item["id"]} for item in chunk]
            # compiled_pg = stmt.compile(
            #     dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
            # )

            try:
                await session.execute(stmt, prepared_chunk)
                await session.commit()
                total_updated += actual_len
            except Exception as e:
                await session.rollback()
                logger.error(
                    f"ошибка обновления записей в таблице {model.__tablename__}. {e}"
                )
                raise e  # BulkUpdateError(message=str(e)) from e
        return {
            "total_records": total_items,
            "updated": total_updated,
            "result": total_items == total_updated,
        }

    @classmethod
    async def bulk_update_field_pg(
        cls,
        session: AsyncSession,
        model: Type[ModelType],
        field_name: str | InstrumentedAttribute,  # имя колонки или сразу колонка
        data: Union[Sequence[Tuple[int, str]], Dict[int, str]],
        *,
        chunk_size: int = 5000,
        commit: bool = True,
        set_updated_at: bool = True,
    ) -> int:
        """
        Массовое обновление одного поля модели Vector_tmp одним запросом на батч
        через PostgreSQL UPDATE ... FROM (VALUES ...).

        Генерирует SQL вида:
            UPDATE table SET field = v.value
            FROM (VALUES ((1, tbl), 'a'), (2, 'b'), ...) AS v((id, tbl), value)
            WHERE table.id = v.id

        Args:
            session:    SQLAlchemy Session (асинхронный).
            model:      ORM-модель.
            field_name: имя обновляемого поля (валидируется по метаданным модели).
            data:       [(id, value), ...] или {id: value}.
            chunk_size: размер батча. Для очень больших списков разбивает на части,
                        чтобы не упереться в лимит размера SQL-запроса.
            commit:     коммитить ли транзакцию в конце.

        Returns:
            Суммарное число обновлённых строк (rowcount).
        """
        mapper = model.__mapper__

        col = mapper.columns.get(field_name)
        if col is None:
            raise ValueError(
                f"Поле {field_name!r} не найдено в модели {model.__name__}"
            )

        field_attr = getattr(model, field_name)  # InstrumentedAttribute для .values()
        field_type = col.type  # тип берём из Column

        # --- Определение PK (поддерживаем только одноколоночный) ---
        pk_cols = list(mapper.primary_key)
        if len(pk_cols) != 1:
            raise NotImplementedError(
                "bulk_update_field_pg поддерживает только одноколоночный PK"
            )
        pk_col = pk_cols[0]
        pk_attr = getattr(model, pk_col.key)
        pk_type = pk_col.type

        # --- Нормализация входа (заодно дедупликация «последний побеждает») ---
        mapping: Dict[int, str] = data if isinstance(data, dict) else dict(data)
        if not mapping:
            return 0
        pairs: List[Tuple[int, str]] = list(mapping.items())

        # --- Подготовка updated_at ---
        updated_at_col = mapper.columns.get("updated_at")
        update_updated_at = set_updated_at and updated_at_col is not None

        if update_updated_at:
            if (
                isinstance(updated_at_col.type, DateTime)
                and updated_at_col.type.timezone
            ):
                # timestamptz — now() уже в UTC
                updated_at_value: ColumnElement = func.now()
            else:
                # timestamp without time zone — «наивное» UTC
                updated_at_value = func.timezone("utc", func.now())

        total = 0
        for start in range(0, len(pairs), chunk_size):
            chunk = pairs[start : start + chunk_size]

            v = values(
                column("id", pk_type),
                column("value", field_type),
                name="v",
            ).data(chunk)

            values_dict = {field_attr: v.c.value}
            if update_updated_at:
                values_dict[getattr(model, "updated_at")] = updated_at_value

            stmt = (
                update(model)
                .where(pk_attr == v.c.id)
                .values(values_dict)
                # Отключаем синхронизацию ORM-сессии — для bulk это лишний оверхед
                .execution_options(synchronize_session=False)
            )

            result = await session.execute(stmt)
            total += result.rowcount or 0

        if commit:
            await session.commit()

        return total

    @classmethod
    async def patch_old(
        cls, obj: Type[ModelType], data: Dict[str, Any], session: AsyncSession
    ) -> Union[ModelType, dict, None]:
        """
        редактирование записи - частичное обновление - только измененные поля
        (для many-to-many добавить проверку изменений в промежуточной таблице)
        :param obj: редактируемая запись
        :param data: изменения в редактируемую запись (могут быть как словарем с полным набором полей
        так и частичным - только с измененными записями
        """
        try:
            # 0. obj -> dict
            record_id = obj.id
            obj_dict = obj.to_dict()
            # 1. отфильтровать только изменения
            updated_data: dict = {
                key: val
                for key, val in data.items()
                if key in obj_dict.keys() and val != obj_dict.get(key)
            }
            if not updated_data:
                raise HTTPException(status_code=500, detail="No change found")
            query = (
                update(cls.model)
                .where(cls.model.id == record_id)
                .values(**updated_data)
            )
            await session.execute(query)
            await session.commit()
            return {"success": True, "data": obj}
        except IntegrityError as e:
            logger.error(f"repository.path IntegrityError. {e}")
            raise AppBaseException(message=str(e.orig), status_code=404)
        except Exception as e:
            logger.error(f"repository.path error. {e}")
            raise AppBaseException(message=str(e), status_code=405)

    @classmethod
    async def patch(
        cls, id: int, update_data: Dict[str, Any], session: AsyncSession
    ) -> bool:
        """
        обновление записи:
        обновляет только те поля и значения, которые пришли
        если нужно обнулить - прислать явно field: None
        data гарантированно должна содержать только существующие поля (валидировать на сервисном уровне или
        получить из гарантированных источников)
        """
        if not update_data:
            # если ничего не пришло значит так надо
            return True
        stmt = (
            update(cls.model)
            .where(cls.model.id == id)
            .values(**update_data)
            .returning(cls.model.id)
        )
        try:
            # выполняется запрос который возвращает one or none
            result = await cls.get_one_or_none(stmt, session)
            if not result:
                await session.rollback()
                raise HTTPException(
                    status_code=404, detail="записи с {id=} не существует"
                )
            # await session.rollback()
            # await session.commit()
            return True
        except IntegrityError as e:
            # Важно! Откатываем транзакцию, так как база данных заблокирует сессию после ошибки
            await session.rollback()

            # Проверяем, что ошибка вызвана именно нарушением уникальности (Unique Violation)
            # Код ошибки в PostgreSQL для unique_violation всегда '23505'
            if e.orig and getattr(e.orig, "pgcode", None) == "23505":
                logger.error(
                    f"Ошибка: Такие данные уже существуют в базе. Детали: {e.orig}"
                )
                return False
            # Если это другая ошибка целостности (например, ForeignKey), пробрасываем её дальше
            raise e

    @classmethod
    async def delete(cls, obj: Type[ModelType], session: AsyncSession) -> bool:
        """
        удаление записи
        :param obj: instance
        """
        # async with session.begin_nested():
        id = obj.id
        await cls.get_related_model_instances(id, session, add=False)
        await session.delete(obj)
        logger.success(f"delete {id} from {cls.model.__name__} ")
        # await session.expunge(obj)
        # можно отвязать и вернуть удаленный объект и проделать с ним вские штуки - например записать заново с новым ID
        return True

    @classmethod
    async def bulk_delete(cls, session: AsyncSession, *conditions: Any) -> int:
        """
        массовое удаление записей по условию
        Универсальный метод для массового удаления по любым условиям.
        :param session: Активная сессия SQLAlchemy
        :param model: Класс модели (например, User)
        :param conditions: Любое количество условий SQLAlchemy (*, >, <, like, in_)
        например roduct.price > 5000
        :return: Количество удаленных строк
        """
        if not conditions:
            raise ValueError("Необходимо передать хотя бы одно условие для удаления.")
        stmt = delete(cls.model).where(*conditions)
        result = await session.execute(stmt)
        return result.rowcount()

    @classmethod
    async def get_by_id(cls, id: int, session: AsyncSession) -> Optional[ModelType]:
        """
        get one record by id
        """
        model = cls.model
        stmt = cls.get_query().where(model.id == id)
        """
        compiled_pg = stmt.compile(dialect=postgresql.dialect())
        logger.critical(str(compiled_pg))
        """
        return await cls.get_one_or_none(stmt, session)

    @classmethod
    async def get_field_by_id(
        cls, id: int, field_name: str, session: AsyncSession
    ) -> Optional[ModelType]:
        """
        получает значение заданного поля по id
        """
        model = cls.model
        column = getattr(model, field_name, None)
        if column is None:
            raise ValueError(
                f"Поле '{field_name}' не найдено в модели {model.__name__}"
            )
        stmt = select(column).where(model.id == id)
        return await cls.get_one_or_none(stmt, session)

    @classmethod
    async def get_repr_by_id(cls, id: int, session: AsyncSession) -> str | None:
        """
        получает строковое представление __repr__
        """
        try:
            model = cls.model
            stmt = cls.get_repr_query().where(model.id == id)
            result = await session.scalar(stmt)
            return repr(result)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Ошибка получения записи: {e}")

    @classmethod
    async def get_by_ids(
        cls, ids_sorted: Tuple[int, ...], session: AsyncSession
    ) -> Optional[List[ModelType]]:
        """
        get records by ids tuple
        получение с сортировкой по списку ids_sorted (должен содержать только уникальные элементы)
        СОРТИРОВКА РЕЗУЛЬТАТА СООТВЕСТВУЕТ ПОРЯДКУ В ИСХОДНОМ ids_sorted
        """
        model = cls.model
        stmt = (
            cls.get_query()
            .where(model.id.in_(ids_sorted))
            .order_by(func.array_position(ids_sorted, model.id))
        )
        result: Optional[List[ModelType]] = await cls.nonpagination(stmt, session)
        return result

    @classmethod
    async def get_by_obj(cls, data: dict, session: AsyncSession) -> Optional[ModelType]:
        """
        получение instance ло совпадению данных данным
        :param data:
        :type data:
        :param session:
        :type session:
        :return:
        :rtype:
        """
        model = cls.model
        valid_fields = {
            key: value for key, value in data.items() if hasattr(model, key)
        }
        if not valid_fields:
            return None
        stmt = select(model).filter_by(**valid_fields)
        return await cls.get_one_or_none(stmt, session)

    @classmethod
    async def get(
        cls,
        after_date: datetime,
        skip: int,
        limit: int,
        session: AsyncSession,
    ) -> tuple:
        """
        Запрос с загрузкой связей и пагинацией
        return Tuple[List[instances], int]
        """
        model = cls.model
        stmt = cls.get_query()
        if hasattr(model, "updated_at"):
            stmt = stmt.where(model.updated_at > after_date)
        stmt = stmt.order_by(model.id.asc())
        # stmt = (cls.get_query().where(model.updated_at > after_date)
        #         .order_by(model.id.asc()))
        result = await cls.pagination(stmt, skip, limit, session)
        return result

    @classmethod
    async def get_all(
        cls,
        after_date: datetime,
        session: AsyncSession,
        limit: int = 20,
    ) -> list:
        """
        Запрос с загрузкой связей NO PAGINATION
        return List[instance]
        """
        model = cls.model
        # stmt = cls.get_query().where(model.updated_at > after_date).order_by(model.id.asc())
        stmt = cls.get_query()
        if hasattr(model, "updated_at"):
            stmt = stmt.where(model.updated_at > after_date)
        stmt = stmt.order_by(model.id.asc())
        if limit:
            stmt = stmt.limit(limit)
        result = await cls.nonpagination(stmt, session)
        return result

    @classmethod
    async def get_by_field(
        cls,
        field_name: str,
        field_value: Any,
        session: AsyncSession,
        **kwargs,
    ):
        """
        поиск по одному полю. поисковый запрос входит в значение поля
        get_by_fields
        """
        try:
            model = cls.model
            column = getattr(model, field_name)
            if kwargs.get("equa") == "icontains":
                stmt = select(model).where(column.icontains(field_value))
            else:
                stmt = select(model).where(column == field_value)
            if orderby := kwargs.get("order_by"):
                if kwargs.get("asc", False):
                    stmt = stmt.order_by(orderby)
                else:
                    stmt = stmt.order_by(desc(orderby))
            stmt = stmt.limit(1)
            return await cls.get_one_or_none(stmt, session)
        except Exception as e:
            raise AppBaseException(message=str(e), status_code=404)

    @classmethod
    async def get_by_field_v2(
        cls, filter: dict, session: AsyncSession
    ) -> Type[ModelType]:
        """
        поиск единственного значения по уникальному полю/полям
        на входе {'field_name': value, ...}
        session.scalar(stmtp) -> ModelType
        """
        model = cls.model
        stmt = cls.get_query().filter_by(**filter)
        result: Type[ModelType] = await session.scalar(stmt)
        return result

    @classmethod
    async def get_list_by_field_v2(
        cls, filter: dict, session: AsyncSession
    ) -> List[ModelType]:
        """
        возвращает список без пагинации instances по фильтру НЕ УНИКАЛЬНЫХ ЗНАЧЕНИЙ
        на входе {'field_name': value, ...}
        session.scalars(stmtp) -> result.all() -> List[ModelType]
        """
        model = cls.model
        stmt = cls.get_query().filter_by(**filter)
        # compiled_pg = stmt.compile(dialect=postgresql.dialect())
        # print(compiled_pg)
        # return session.scalars(stmt)
        return await cls.nonpagination(stmt, session)

    @classmethod
    async def get_by_fields(
        cls, filter: dict, session: AsyncSession
    ) -> Union[Type[ModelType], None]:
        """
        фильтр по нескольким полям
        filter = {<имя поля>: <искомое значение>, ...},
        AND
        """
        try:
            model = cls.model
            conditions = []
            for key, value in filter.items():
                column = getattr(model, key)
                if value is None:
                    conditions.append(column.is_(None))
                else:
                    conditions.append(column == value)
            stmt = select(model).where(and_(*conditions))
            return await cls.get_one_or_none(stmt, session)
        except Exception as e:
            raise AppBaseException(message=str(e), status_code=404)

    @classmethod
    async def get_by_field_values(
        cls,
        session: AsyncSession,
        field_name: str,
        values: List[Any],
    ) -> List[ModelType]:
        """
        фильтр по нескольким значениям поля (IN)
        """
        model = cls.model
        # Безопасно получаем атрибут модели по его строковому имени
        model_field = getattr(model, field_name, None)

        # Защита от передачи несуществующего поля
        if model_field is None:
            raise ValueError(f"Модель {model.__name__} не имеет поля '{field_name}'")
        stmt = cls.get_query().where(model_field.in_(values))
        return await cls.nonpagination(stmt, session)

    @classmethod
    async def get_all_count(cls, session: AsyncSession) -> int:
        """колитчество всех записей в таблице DELETE"""
        # count_stmt = select(func.count()).select_from(model)
        model = cls.model
        count_stmt = await cls.get_count(select(model), session)
        result = await session.execute(count_stmt).scalar()
        return result

    @classmethod
    async def search(
        cls,
        search: str,
        skip: int,
        limit: int,
        session: AsyncSession,
    ) -> Tuple[List[int], int]:
        """
        НЕ УДАЛЯТЬ !!! ИСПОЛЬЗУЕТСЯ В PREACT
        Поиск по всем заданным текстовым полям основной таблицы
        через raw sql и limit
        """
        try:
            model = cls.model
            # query = cls.get_query()
            query = cls.get_short_query()
            id_query, count_query = get_sql_search(
                query, search, limit=limit, offset=skip
            )
            raw_sql = str(
                id_query.compile(
                    dialect=postgresql.dialect(),
                    compile_kwargs={"render_postcompile_parameters": True},
                )
            )
            logger.pretty(raw_sql, title="raw_sql for repository.search")

            # 1. Получаем список ID:
            response = await session.execute(id_query)
            ids = response.scalars().all()
            # 2. Получаем общее кол-во:
            response = await session.execute(count_query)
            total = response.scalar()
            result = await cls.get_by_ids(ids, session)
            return result if result else [], total
        except Exception as e:
            raise AppBaseException(
                message=f"core.repository.error: {str(e)}", status_code=404
            )

    @classmethod
    async def search_all(
        cls,
        search: str,
        session: AsyncSession,
        limit: int = 20,  # длина списка поисковой выдачи - что бы не уложить сервер
    ) -> List[Row[Any] | RowMapping | Any]:
        """
        НЕ УДАЛЯТЬ !!!
        ТОЖЕ ЧТО И search above but no pagination with limit
        """
        try:
            model = cls.model
            query = cls.get_query()
            id_query, count_query = get_sql_search(query, search, limit=limit)
            # 1. Получаем список ID:
            response = await session.execute(id_query)
            ids = response.scalars().all()
            result = await cls.get_by_ids(ids, session)
            return result if result else []
        except Exception as e:
            raise AppBaseException(message=str(e), status_code=404)

    @classmethod
    async def get_list_paging(
        cls,
        skip: int,
        limit: int,
        session: AsyncSession,
    ) -> Tuple[List[Dict], int]:
        """Запрос с загрузкой связей и пагинацией - ListView плиткой ? используется?"""
        model = cls.model
        stmt = cls.get_short_query().offset(skip).limit(limit)
        # fields = get_sqlalchemy_fields(stmt, exclude_list=['description*',])
        # stmt = select(*fields)

        # получение результата всех записей
        # total = cls.get_all_count(model, session)
        # result = await session.execute(stmt)
        # rows: List[Dict] = result.mappings().all()
        # return rows, total
        stmt = stmt.order_by(model.id.asc())
        # stmt = (cls.get_query().where(model.updated_at > after_date)
        #         .order_by(model.id.asc()))
        result = await cls.pagination(stmt, skip, limit, session)
        return result

    @classmethod
    async def get_list(
        cls,
        session: AsyncSession,
    ) -> List[Type[ModelType]]:
        """Запрос с загрузкой связей без пагинации (для справочников)"""
        model = cls.model
        stmt = cls.get_short_query()
        # compiled_pg = stmt.compile(dialect=postgresql.dialect())
        result = await session.execute(stmt)
        res: List[Type[ModelType]] = result.scalars().all()
        return res

    @classmethod
    async def get_index(cls, session: AsyncSession, **kwargs) -> int:
        """
        получение записей для
        заполнения поля search_content, по которому будет индексирование проводиться
        kwargs: {имя поля: значение, ...
        + search_content: True}
        если search_content: True - все записи
        если search_content: False - только пустые поля search_content (initial filing)
        """
        model = cls.model
        # 1. собираем фильтр из kwargs
        valid_fields = {
            key: value for key, value in kwargs.items() if hasattr(model, key)
        }
        stmt = cls.get_query().filter_by(**valid_fields)
        result = await session.execute(stmt)
        items = result.scalars().all()
        return items

    @classmethod
    async def my_bulk_updates(cls, data: List[Dict[str, Any]], session: AsyncSession):
        """
        массовове обновление данных. каждый словарь должен содержать 'id': int
        запускается через роутер
        """
        try:
            model = cls.model
            await session.execute(update(model), data)
        except Exception as e:
            raise AppBaseException(message=str(e), status_code=404)

    @classmethod
    async def get_image_id(cls, id: int, session: AsyncSession) -> str:
        """
        получение image_id по id: для моделей основанных на
        app.core.models.image_mixin.ImageMixin
        """
        model = cls.model
        # проверка наличия поля image_id
        stmt = select(model.image_id).where(model.id == id)
        return await cls.get_one_or_none(stmt, session)

    @classmethod
    async def get_full_with_pagination(
        cls,
        skip: int,
        limit: int,
        session: AsyncSession,
    ) -> tuple:
        """
        Запрос полного списка с загрузкой связей и пагинацией
        return Tuple[List[instances], int]
        """
        try:
            model = cls.model
            stmt = cls.get_query().order_by(model.id.asc())
            result = await cls.pagination(stmt, skip, limit, session)
            return result
        except Exception as e:
            raise AppBaseException(
                message=f"get_full_with_pagination.error; {str(e)}", status_code=404
            )

    @classmethod
    async def get_full(cls, session: AsyncSession, limit: int = 20) -> list:
        """
        Запрос полного списка с загрузкой связей NO PAGINATION - ОСТОРОЖНО МОЖЕТ БЫТЬ ОЧЕНЬ БОЛЬШИМ
        return List[instance]
        """
        try:
            model = cls.model
            stmt = cls.get_query().order_by(model.id.asc())
            if limit:
                stmt = stmt.limit(limit)
            result = await cls.nonpagination(stmt, session)
            return result
        except Exception as e:
            raise AppBaseException(message=f"get_full.error; {str(e)}", status_code=404)

    @classmethod
    async def search_by_conditions(cls, filter: dict, session: AsyncSession, **kwargs):
        """
        фильтр по нескольким полям, несколько значений для каждого поля
        filter = {<имя поля>: [<искомое значение>,...], ...},
        """
        try:
            model = cls.model
            stmt = select(model)
            for key, value in filter.items():
                column = getattr(model, key)
                if value is None:
                    stmt = stmt.where((column.is_(None)))
                elif isinstance(value, Union[List, Tuple]):
                    conditions = [column.icontains(val) for val in value]
                    stmt = stmt.where(or_(*conditions))
                else:
                    stmt = stmt.where(column == value)
            # from sqlalchemy.dialects import postgresql
            # compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
            result = await session.execute(stmt)
            return result.scalars().all()
        except Exception as e:
            raise AppBaseException(
                message=f"search_by_conditions.error; {str(e)}", status_code=404
            )

    @classmethod
    async def search_by_list_value_exact(
        cls,
        filter: List[Any],
        field: str,
        session: AsyncSession,
        **kwargs,
    ):
        """
        фильтр по нескольким значениям поля (полное совпадение)
        """
        try:
            model = cls.model
            column = getattr(model, field)
            stmt = cls.get_query().where(column.in_(filter))
            result = await session.execute(stmt)
            return result.scalars().all()
        except Exception as e:
            raise AppBaseException(
                message=f"search_by_list_value_exact.error; {str(e)}", status_code=404
            )

    @classmethod
    async def sync_items_by_path(
        cls,
        session: AsyncSession,
        current_model,  # Например, модель Category
        start_id: int,
        path_str: str,
        skip_keys: set,
    ) -> int:
        """
        Синхронизирует search_content у всех Item, связанных с измененной записью.
        Решает проблему DuplicateAliasError через алиасы.
        """
        try:  # 1. Получаем классы моделей
            ItemModel = get_model_by_name("Item")
            DrinkModel = get_model_by_name("Drink")
            # Используем алиасы, чтобы SQLAlchemy не путалась при джоинах
            target_drink = aliased(DrinkModel)
            target_item = aliased(ItemModel)

            # 2. Строим запрос от текущей модели к целям (Item, Drink)
            stmt = select(target_item, target_drink).select_from(current_model)

            # 3. Динамическая цепочка JOIN по метаданным
            active_model_class = current_model
            path_parts = path_str.split(".")

            for part in path_parts:
                mapper = inspect(active_model_class)
                # Находим имя relationship
                rel_key = next(
                    (
                        r.key
                        for r in mapper.relationships
                        if r.mapper.class_.__name__.lower() == part.lower()
                    ),
                    None,
                )

                if not rel_key:
                    raise AttributeError(
                        f"Связь '{part}' не найдена в модели {active_model_class.__name__}"
                    )

                # Определяем, к какому классу прыгаем
                next_model_class = getattr(
                    active_model_class, rel_key
                ).property.mapper.class_

                # Подменяем на алиас, если дошли до Drink или Item
                if next_model_class == DrinkModel:
                    step_target = target_drink
                elif next_model_class == ItemModel:
                    step_target = target_item
                else:
                    step_target = next_model_class

                # Выполняем JOIN через атрибут отношения
                stmt = stmt.join(step_target, getattr(active_model_class, rel_key))
                active_model_class = next_model_class

            # 4. Фильтруем по ID и выполняем
            stmt = stmt.where(current_model.id == start_id)
            result = await session.execute(stmt)
            rows = result.all()

            if not rows:
                logger.info("sync_items_by_path. no records for update")
                return 0
            # 5. Обработка и обновление
            processed_drinks: list = []
            for item_obj, drink_obj in rows:
                if drink_obj.id not in processed_drinks:
                    drink_dict = drink_obj.to_dict_fast()
                    content = extract_text_ultra_fast(drink_dict, skip_keys).lower()
                    processed_drinks.append(drink_obj.id)
                    item_obj.search_content = content

            # 6. Принудительная синхронизация с БД
            await session.flush()
            logger.success(f"updated {len(rows)} records")
            return len(rows)
        except Exception as e:
            raise AppBaseException(
                message=f"sync_items_by_path.error; {str(e)}", status_code=404
            )

    @classmethod
    async def get_keyset(
        cls,
        session: AsyncSession,
        last_id: int = None,
        limit: int = 15,
    ) -> dict:
        """
        постраничный вывод по keyset
        не знает сколько страниц всего, но быстрый доступ для страниц > 10
        """
        model = cls.model
        # Условие Keyset: (score < last_score) ИЛИ (score == last_score И id < last_id)
        stmt = cls.get_query()
        if last_id is not None:
            stmt = stmt.where(model.id < last_id)
        # Сортировка по score, затем по id для стабильности
        stmt = stmt.order_by(desc(model.id)).limit(limit)
        result = await session.execute(stmt)
        return result.all()

    @classmethod
    async def get_with_filter_simple(
        cls,
        session: AsyncSession,
        related_model: ModelType,  # Модель, по которой фильтруем
        filters: Dict[str, Any],  # {field_name: value, ...}
        skip: int,
        limit: int,
        query_type: int = 0,
    ):
        """
        фильтрация по relationships model fields
        если связи model - related_model не существует - будет ошибка
        query_type типа запроса
        0 - голый
        1 - short
        2 - full
        """
        model = cls.model
        match query_type:
            case 0:
                query = select(model)
            case 1:
                query = cls.get_short_query()
            case 2:
                query = cls.get_query()
            case _:
                query = select(model)
        query = query.join(related_model).filter_by(**filters)
        items, total = await cls.pagination(query, skip, limit, session)
        # result = await session.scalars(query)
        return items, total

    @classmethod
    async def get_with_filter_complex(
        cls,
        session: AsyncSession,
        related_model: ModelType,  # Модель, по которой фильтруем
        filters: Dict[str, Any],  # {field_name: value, ...}
        root_filter: Dict[str, Any],
        skip: int,
        limit: int,
        query_type: int = 0,
    ):
        """
        фильтрация по relationships model fields
        если связи model - related_model не существует - будет ошибка
        +root_filter by root level
        query_type типа запроса
        0 - голый
        1 - short
        2 - full
        """
        model = cls.model
        match query_type:
            case 0:
                query = select(model)
            case 1:
                query = cls.get_short_query()
            case 2:
                query = cls.get_query()
            case _:
                query = select(model)
        # description is None hardcoded
        description_column = getattr(model, "description")
        query = query.filter_by(**root_filter).where(description_column.is_not(None))
        query = query.join(related_model).filter_by(**filters)
        # compiled_pg = query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
        # print('==========', compiled_pg)
        items, total = await cls.pagination(query, skip, limit, session)
        # result = await session.scalars(query)
        return items, total

    @classmethod
    def get_scalar_fields(cls) -> Set[str]:
        """Получить имена скалярных полей модели"""
        model = cls.model
        return {c.name for c in model.__table__.columns}

    @classmethod
    def get_relationship_fields(cls) -> Set[str]:
        """Получить имена полей-отношений модели"""
        model = cls.model
        mapper = inspect(model)
        return {rel.key for rel in mapper.relationships}

    @classmethod
    def get_many_to_many_fields(cls) -> list:
        """Определяет поля many-to-many"""
        model = cls.model
        mapper = inspect(cls.model)
        many_to_many = []

        for rel in mapper.relationships:
            # Проверяем, что это many-to-many (есть промежуточная таблица)
            if hasattr(rel, "secondary") and rel.secondary is not None:
                many_to_many.append(rel.key)
        return many_to_many

    @classmethod
    def get_item_drink(cls, id: int) -> Optional[Select]:
        """SHALL BE IMPLEMENTED IN SUPPORT REPOSITORIES"""
        return None

    @classmethod
    def where_item_ids(cls, id: int) -> Optional[List]:
        """
        условие отбора item.ids
        применение select(Item.id, Item.drink_id).where(*where_item_ids)
        перегрузить для нужных моделей
        """
        return None

    @classmethod
    def get_items_ids(cls, id: int, model_name: str = "Item") -> Optional[Select]:
        """
        select для отбора item.ids
        """
        # имя таблицы + проекта
        if model_name != "Item":
            return None
        where_ids = cls.where_item_ids(id)
        if where_ids is None:
            return None
        item: Type[ModelType] = get_model_by_name(model_name)
        tbl = tbl_name(item)
        # tbl = f"{item.__name__.lower()}_{settings.COMPOSE_PROJECT_NAME}"
        # return select(item.id, tbl).where(*where_ids)
        return select(
            item.id.label("id"),
            literal_column(f"'{tbl}'").label("tbl"),
            literal_column("'p'").label("vector_status"),
        ).where(*where_ids)

    @classmethod
    def get_missing_vectors(
        cls, id: int, vector: Type[ModelType], model_name: str = "Item"
    ) -> Optional[Select]:
        """
        SELECT items.id, tbl, 'p' AS vector_status
        только отсутствующие в vector_tmp
        """
        core_query = cls.get_items_ids(id, model_name)
        if core_query is None:
            return None

        base_query = core_query.subquery()

        # ЯВНО перечисляем колонки — не тащим NULL из outerjoin
        query = (
            select(
                base_query.c.id,
                base_query.c.tbl,
                base_query.c.vector_status,
            )
            .outerjoin(
                vector,
                (vector.id == base_query.c.id) & (vector.tbl == base_query.c.tbl),
            )
            .where(vector.id.is_(None))
        )
        return query

    @classmethod
    def bulk_insert_missing_vectors(cls, id: int, model_name: str = "Item"):
        from app.core.models.vector_tmp import Vector_tmp

        vector = Vector_tmp

        select_query = cls.get_missing_vectors(id, vector, model_name)
        if select_query is None:
            return None

        # порядок колонок строго соответствует SELECT выше
        insert_stmt = pg_insert(Vector_tmp).from_select(
            ["id", "tbl", "vector_status"],
            select_query,
        )
        # защита от гонки триггеров
        insert_stmt = insert_stmt.on_conflict_do_nothing(index_elements=["id", "tbl"])

        # x = insert_stmt.compile(dialect=postgresql.dialect())
        # print(str(x))
        return insert_stmt

    @classmethod
    def generate_trigger_sql(cls, model_name: str = "Item") -> Optional[str]:
        """
        generator trigger
        """
        try:
            table_name = cls.model.__tablename__
        except Exception:
            return None

        placeholder_val = 999999999
        orm_query = cls.bulk_insert_missing_vectors(
            id=placeholder_val, model_name=model_name
        )
        if orm_query is None:
            return None

        compiled_engine = orm_query.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
        raw_insert_sql = str(compiled_engine).strip().rstrip(";")

        trigger_insert_sql = raw_insert_sql.replace(str(placeholder_val), "NEW.id::INT")

        trigger_script = f"""
    DROP TRIGGER IF EXISTS tg_vtmp_upsert_{table_name} ON "{table_name}";
    CREATE OR REPLACE FUNCTION tg_func_vtmp_insert_{table_name}()
    RETURNS TRIGGER AS $function$
    BEGIN
        {trigger_insert_sql};
        RETURN NEW;
    END;
    $function$ LANGUAGE plpgsql;

    CREATE TRIGGER tg_vtmp_upsert_{table_name}
    AFTER INSERT OR UPDATE ON "{table_name}"
    FOR EACH ROW
    EXECUTE FUNCTION tg_func_vtmp_insert_{table_name}();
    """
        return trigger_script.strip()

    @classmethod
    def generate_delete_trigger_sql(cls, model_name: str = "Item") -> Optional[str]:
        """
        Генерирует RAW SQL триггера BEFORE DELETE.
        При удалении строки помещает связанные items.id в vector_tmp
        (чтобы фоновый воркер успел удалить/переиндексировать векторы).
        """
        # 1. Имя таблицы (используем __tablename__, а не __name__ — важно для SQL)
        try:
            table_name = cls.model.__tablename__
        except Exception:
            return None

        placeholder_val = 999999999

        # 2. ORM-запрос на вставку отсутствующих векторов
        orm_query = cls.bulk_insert_missing_vectors(
            id=placeholder_val, model_name=model_name
        )
        if orm_query is None:
            return None

        # 3. Компиляция в RAW SQL с literal_binds
        compiled = orm_query.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
        raw_insert_sql = str(compiled).strip().rstrip(";")

        # 4. Подстановка OLD.id вместо плейсхолдера
        trigger_insert_sql = raw_insert_sql.replace(str(placeholder_val), "OLD.id::INT")

        # 5. Итоговый скрипт: DROP + CREATE (идемпотентно на любой версии PG)
        trigger_script = f"""
    DROP TRIGGER IF EXISTS tg_vtmp_delete_{table_name} ON "{table_name}";

    CREATE OR REPLACE FUNCTION tg_func_vtmp_delete_{table_name}()
    RETURNS TRIGGER AS $function$
    BEGIN
        {trigger_insert_sql};
        RETURN OLD;
    END;
    $function$ LANGUAGE plpgsql;

    CREATE TRIGGER tg_vtmp_delete_{table_name}
    BEFORE DELETE ON "{table_name}"
    FOR EACH ROW
    EXECUTE FUNCTION tg_func_vtmp_delete_{table_name}();
    """
        return trigger_script.strip()

    @classmethod
    def from_clause(cls, *args, **kwargs) -> Tuple:
        """
        outejoin-s for orm to raw query
        статичская часть запроса - для заполнения поля search_source таболицы Vector_tmp
        пример см ItemRepository
        """
        pass

    # ----------
    @classmethod
    async def fill_search_source_single(
        cls, item_ids: list[int]  # Vector_tmp или другая
    ):
        """
        заполнение поля search_source таблицы Vector_tmp без цикле
        filter = {"search_source__isnull": True, "tbl": tbl}
        """
        # размер batch: отличается от postgresql chunk_size (меньше потому что этот цикл более нагруженный
        vector_table = Vector_tmp
        # имя таблицы для индекса - имя модели_имя приложения (test, wine)
        tbl = tbl_name(cls.model)
        query: Select = select(vector_table.id).where(vector_table.id.in_(item_ids))
        # *build_conditions(vector_table, filter)
        src, aliases, i, d = cls.from_clause()
        src = src.where(i.id.in_(item_ids))
        stmt = (
            update(vector_table)
            .where(
                and_(
                    vector_table.id == src.c.id,
                    vector_table.tbl == tbl,
                    vector_table.search_source.is_(None),
                )
            )
            .values(search_source=src.c.full_text)
            .returning(vector_table.id)
        )
        async with db_manager.session_maker() as session:
            updated = (await session.execute(stmt)).scalars().all()
            await session.commit()
        return updated

    @classmethod
    async def fill_vector_single(
        cls,
        model: Type[ModelType],  # Vector_tmp или другая
        item_ids: list[int],
        # tbl_name: str,
    ):
        """
        эмбеддинг поля search_source и сохранение в таблицу VectorSparseTmp
        """

        def upd_status(model, ids, current_sts: str, new_sts: str):
            """query for update status vector_tmp"""
            return (
                update(model)
                .where(model.vector_status == current_sts, model.id.in_(item_ids))
                .values(vector_status=new_sts)
            )

        async def get_search_source(
            model, item_ids, current_sts: str = "p", new_sts: str = "c"
        ) -> List[Tuple[int, str, str]]:
            query: Select = select(model.id, model.tbl, model.search_source).where(
                model.id.in_(item_ids)
            )
            """получение данных и их замораживание статусом"""
            try:
                async with db_manager.session_maker() as session:
                    response = (await session.execute(query)).all()
                    if response is None:
                        return 0
                    # изменение статуса защита от гонки
                    upd_query = upd_status(model, item_ids, current_sts, new_sts)
                    await session.execute(upd_query)
                    await session.commit()
                return response
            except Exception as e:
                logger.error(f"fill_vector_single.get_search_source: {e}")
                raise Exception

        async def embedding(
            response: List[Tuple[int, str, str]],
        ) -> list[tuple[int, dict[str, float] | None]]:
            # embedding
            res = [(tuple(a), c) for *a, c in response]
            subtotal = len(res)
            try:
                embedding_pairs = await sparse_client.embed_pairs(
                    res, embed_chunk_size=subtotal
                )
                return embedding_pairs
            except Exception as e:
                logger.error(f"fill_vector_single.embedding: {e}")
                raise Exception

        async def save_embeddings(
            embedding_pairs: list[tuple[int, dict[str, float] | None]], model, ids
        ):
            # save embeddings
            try:
                async with db_manager.session_maker() as session:
                    await cls.bulk_insert_sparse_tokens(
                        session, VectorSparseTmp, embedding_pairs
                    )
                    # await cls.bulk_update_sparse_vec(session, Vector_tmp, embedding_pairs)
                    # удаление из vector_tmp обработанных записей
                    stmt = delete(model).where(
                        model.id.in_(ids),
                        model.vector_status == "c",
                    )
                    result = await session.execute(stmt)
                    await session.commit()

            except Exception as e:
                logger.error(f"fill_vector_single.save_embeddings: {e}")
                raise Exception

        try:

            response: List[Tuple[int, str, str]] = await get_search_source(
                model, item_ids
            )
            if response == 0:
                return 0
            subtotal = len(response)
            embedding_pairs: list[tuple[int, dict[str, float] | None]] = (
                await embedding(response)
            )
            if embedding_pairs is None:
                return 0
            await save_embeddings(embedding_pairs, model, item_ids)
            # logger.info(f"обработано {subtotal} записей.")
            return subtotal
        except Exception as e:
            logger.error(e)

    @classmethod
    async def bulk_update_sparse_vec(
        cls,
        session: AsyncSession,
        model: type[Vector_tmp],
        updates_data: list[tuple[tuple[int, str], dict[str, float]]],
    ) -> None:
        """
        Массово обновляет поле sparse_vec в таблице Vector_tmp.

        :param session: Асинхронная сессия SQLAlchemy (AsyncSession)
        :param model: Класс модели (Vector_tmp)
        :param updates_data: Список кортежей [((id, tbl), sparse_vec_dict), ...]
        :param tbl_name: Значение поля tbl (нужно, так как PK составной: id + tbl).
                         Если None — обновление пройдет только по совпадению id.
        """
        if not updates_data:
            return

        # Вариант 1: Стандартный ORM bulk update по полному первичному ключу (id, tbl)
        # SQLAlchemy автоматически сопоставит ключи словарей с колонками PK
        mappings = [
            {"id": row_id[0], "tbl": row_id[1], "sparse_vec": vec_data}
            for row_id, vec_data in updates_data
        ]
        await session.execute(update(model), mappings)
        await session.commit()

    @classmethod
    async def bulk_insert_sparse_tokens(
        cls,
        session: AsyncSession,
        model: type[VectorSparseTmp],
        updates_data: list[tuple[tuple[int, str], dict[str, float]]],
    ) -> None:
        """
        Массово записывает развернутые разреженные векторы в таблицу VectorSparseTmp.

        :param session: Асинхронная сессия SQLAlchemy (AsyncSession)
        :param model: Класс модели (VectorSparseTmp)
        :param updates_data: Список кортежей [((item_id, tbl), sparse_vec_dict), ...]
        """
        if not updates_data:
            return

        # 1. Очищаем старые невыгруженные токены для этих (tbl, item_id),
        # чтобы при повторном эмбеддинге до синка не оставались лишние токены от прошлой версии
        for (item_id, tbl), _ in updates_data:
            await session.execute(
                delete(model).where(model.tbl == tbl, model.id == item_id)
            )

        # 2. Собираем плоский список строк для массовой вставки
        rows = []
        for (item_id, tbl), vec_data in updates_data:
            if not vec_data:
                # Маркерная запись для удаления/обнуления документа в ClickHouse
                rows.append(
                    {
                        "tbl": tbl,
                        "id": item_id,
                        "token": "",
                        "weight": 0.0,
                    }
                )
            else:
                for token, weight in vec_data.items():
                    rows.append(
                        {
                            "tbl": tbl,
                            "id": item_id,
                            "token": str(token),
                            "weight": float(weight),
                        }
                    )

        # 3. Выполняем массовый UPSERT батчами (PostgreSQL имеет лимит 65535 параметров на запрос)
        batch_size = 5000
        for i in range(0, len(rows), batch_size):
            batch = rows[i : i + batch_size]
            stmt = pg_insert(model).values(batch)
            stmt = stmt.on_conflict_do_update(
                index_elements=["tbl", "id", "token"],
                set_={"weight": stmt.excluded.weight},
            )
            await session.execute(stmt)
        await session.commit()

    @classmethod
    async def full_reindexation(cls, session: AsyncSession):
        """
        запуск полной переиндексации таблицы по splade индексу
        """
        vector_model = Vector_tmp
        tbl = tbl_name(cls.model)
        select_stmt = select(
            cls.model.id,
            literal(tbl).label("tbl"),
            # literal_column(f"'{tbl}'").label("tbl")   # если просто literal не сработает
        )
        insert_stmt = (
            pg_insert(vector_model)
            .from_select(["id", "tbl"], select_stmt)
            .on_conflict_do_nothing(index_elements=["id", "tbl"])
        )

        result = await session.execute(insert_stmt)
        await session.commit()
        return result.rowcount

    @classmethod
    def get_photo_query(cls) -> Select:
        """
        метод для возврата id, display_name
        """
        try:
            model = cls.model
            query = select(
                model.id,
                func.coalesce(model.name, model.name_ru, model.name_fr).label(
                    "display_name"
                ),
            )
            return query
        except Exception as e:
            logger.error(f"get_photo_query.error: {e}")
            raise Exception

    @classmethod
    async def get_display_name_by_ids(
        cls, ids_sorted: Tuple[int, ...], session: AsyncSession
    ) -> Optional[List[ModelType]]:
        """
        get records by ids tuple
        получение с сортировкой по списку ids_sorted (должен содержать только уникальные элементы)
        СОРТИРОВКА РЕЗУЛЬТАТА СООТВЕСТВУЕТ ПОРЯДКУ В ИСХОДНОМ ids_sorted
        """
        model = cls.model
        stmt = cls.get_photo_query()
        logger.warning(ids_sorted)
        stmt = stmt.where(model.id.in_(ids_sorted)).order_by(
            func.array_position(ids_sorted, model.id)
        )
        # result = (await session.scalars(stmt)).all()
        logger.warning(f'{len((await session.scalars(stmt)).all())=}')
        logger.warning(f'{len((await session.execute(stmt)).all())=}')
        result = await session.execute(stmt)
        response = result.mappings().all()
        return response

    @classmethod
    async def search_fuzzy(
        cls, search: str, offset: int, limit: int, session: AsyncSession
    ):
        """
        заглушка
        """
        model = cls.model
        stmt = Select(model.id).where(or_(getattr(model, "name").icontains(search)))
        stmt = stmt.offset(offset).limit(limit)
        total = await get_count(stmt, session)
        result = await session.scalars(stmt)
        return result.all(), total


class HandbookRepository(SearchRepositoryMixin, Repository):
    """
    repository для справочников:
    стандратный репо + поиск  unaccent (включает диакретические символы)
    """

    pass
