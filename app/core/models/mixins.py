# app.core.model.mixins.py
from typing import Any, Optional
from sqlalchemy import String, Index, func, text, Text
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import declared_attr, Mapped, mapped_column
from sqlalchemy.schema import Computed
from sqlalchemy.dialects.postgresql import CHAR

# ---------------------------------------------------------
# ГЛАВНЫЙ СУПЕР-МИКСИН ДЛЯ АВТОМАТИЧЕСКОЙ СБОРКИ АРГУМЕНТОВ
# В МОДЕЛИ ИСПОЛЬЗУЮЩЕЙ МИСКСИНЫ НА ОСНВОЕ ЭТОГО
# ВАЖНО: Вместо __table_args__ пишем _local_table_args.
# Сюда пишем ТОЛЬКО локальные уникальные ключи этой конкретной модели.
# GeneralMixin сам заберет их, найдет индексы в SearchMixin и DynamicCompositeUniqueMixin,
# склеит всё вместе и правильно отдаст в SQLAlchemy.
# ---------------------------------------------------------


class GeneralMixin:
    """
    Базовый миксин, который избавляет от костылей.
    Он автоматически собирает все индексы из методов __extra_indices__
    всех унаследованных миксинов и склеивает их с локальными аргументами модели.
    """

    @declared_attr.directive
    def __table_args__(cls):
        # 1. Собираем локальные аргументы, если они объявлены в самой модели под именем _local_table_args
        local_args = getattr(cls, "_local_table_args", ())
        if isinstance(local_args, tuple):
            local_args = list(local_args)
        elif isinstance(local_args, dict):
            local_args = [local_args]
        else:
            local_args = [local_args]

        # 2. Автоматически собираем индексы из всех родительских миксинов по MRO
        mixin_args = []
        for base in cls.__mro__:
            # Ищем наш кастомный метод сборки индексов в миксинах
            if "__extra_indices__" in base.__dict__:
                method = base.__dict__["__extra_indices__"]
                if isinstance(method, classmethod):
                    method = method.__func__
                if callable(method):
                    mixin_args.extend(method(cls))

        # Возвращаем единый кортеж для SQLAlchemy — без дубликатов и костылей
        final_args = []
        for arg in local_args + mixin_args:
            if arg not in final_args:
                final_args.append(arg)

        return tuple(final_args)


class Search(GeneralMixin):
    """Миксин полнотекстового поиска (FTS)"""

    @declared_attr
    def search_content(cls) -> Mapped[Optional[str]]:
        return mapped_column(Text, deferred=True, nullable=True)

    @declared_attr
    def search_vector(cls):
        return mapped_column(
            TSVECTOR,
            Computed(
                "to_tsvector('simple', coalesce(search_content, ''))", persisted=True
            ),
        )

    @classmethod
    def __extra_indices__(cls):
        # Передаем строку имени столбца — теперь Alembic увидит её идеально
        return [
            Index(
                f"idx_{cls.__tablename__}_search_vector_gin",
                "search_vector",
                postgresql_using="gin",
            )
        ]

    @classmethod
    def __extra_constraints__(cls):
        """Обычный classmethod вместо declared_attr для безопасности события"""
        index_name = f"idx_{cls.__tablename__}_search_vector_gin"[:63]
        return [Index(index_name, "search_vector", postgresql_using="gin")]


class Search2(GeneralMixin):
    """
    Миксин для хранения search_content.
    Данные векторизуются и передаются в ClickHouse для поиска.
    """

    @declared_attr
    def search_content(cls) -> Mapped[Optional[str]]:
        return mapped_column(Text, deferred=True, nullable=True)

    @declared_attr
    def vector_status(
        cls,
    ) -> Mapped[str]:  # Статус не должен быть Optional, так как есть default
        """
        Статус индексирования search_content:
            • 'p' (pending) — текст изменился в Postgres, вектор устарел или еще не создан.
            • 'c' (calculated) — Python сгенерировал вектор и сохранил его в эту таблицу. Строка ждет отправки в ClickHouse.
        """
        return mapped_column(CHAR, nullable=False, default="p")

    @classmethod
    def __extra_indices__(cls):
        # Безопасно получаем имя таблицы. Если оно еще не инициализировано, используем имя класса
        tablename = getattr(cls, "__tablename__", cls.__name__.lower())

        # Обрезаем имена до 63 символов (жесткое ограничение PostgreSQL для имен индексов)
        idx_p_name = f"idx_{tablename}_vec_status_pending"[:63]
        idx_c_name = f"idx_{tablename}_vec_status_ready"[:63]

        # Для postgresql_where ОБЯЗАТЕЛЬНО передаем текстовое выражение text(),
        # чтобы избежать ошибок компиляции объектов на этапе инициализации миксина.
        return [
            # Индекс для воркера, который ищет новые задачи на векторизацию
            Index(
                idx_p_name,
                "vector_status",
                postgresql_where=text("vector_status = 'p'"),
            ),
            # Индекс для синхронизатора, который ищет готовые векторы для отправки в ClickHouse
            Index(
                idx_c_name,
                "vector_status",
                postgresql_where=text("vector_status = 'c'"),
            ),
        ]


# ---------------------------------------------------------
# МИКСИН 1: Одиночный уникальный индекс (lower + unaccent)
# ---------------------------------------------------------
class UniqueNormalizedNameMixin(GeneralMixin):
    """
    Автоматически добавляет уникальный функциональный индекс
    по нижнему регистру без диакритики для поля 'name'.
    """

    __tablename__: str
    name: Mapped[str] = mapped_column(String, nullable=False)

    @classmethod
    def __extra_indices__(cls):
        """в случае изменения в индексе - изменить суффикс _м1 на следубщи1/другйо иначе
        alembic не увидит изменения
        индекс должен начинаться с uq_idx (см is_tracked_problematic_index in mogrations/env.py
        """
        index_name = f"uq_idx_{cls.__tablename__}_norm_name_v3"[:63]
        # Достаем реальный объект колонки "name" из таблицы текущего класса

        return [
            Index(
                index_name,
                func.immutable_unaccent(func.lower(text("name"))),
                unique=True,
            )
        ]


# ---------------------------------------------------------
# МИКСИН 2: Динамический составной индекс (FK + lower + unaccent)
# ---------------------------------------------------------
class DynamicCompositeUniqueMixin(GeneralMixin):
    """
    Автоматически строит составной уникальный индекс по паре:
    [Динамическое поле связи] + [unaccent(lower(name))]
    применение
    class Drink(DynamicCompositeUniqueMixin, Base):
        __tablename__ = 'drinks'
        # Задаем параметр для миксина: составной индекс будет строиться с country_id
        __composite_fk_field__ = "country_id"

        country_id = Column(Integer, nullable=True) # Обычный ваш ForeignKey
        alcohol = Column(Integer)
    """

    __tablename__: str
    name: Mapped[str] = mapped_column(String, nullable=True)

    @classmethod
    def __extra_indices__(cls):
        fk_field_name = getattr(cls, "__composite_fk_field__", None)
        if not fk_field_name:
            return []

        index_name = f"uq_idx_{cls.__tablename__}_{fk_field_name}_name_v1"[:63]
        return [
            Index(
                index_name,
                text(fk_field_name),
                func.public.immutable_unaccent(func.lower(text("name"))),
                unique=True,
                postgresql_nulls_not_distinct=True,  # Обработка NULL как идентичных (PG 15+)
            )
        ]
