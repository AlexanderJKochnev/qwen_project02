# app/support/drink/repository.py
from typing import List, Optional

from loguru import logger
from sqlalchemy import Column, func, or_, select, Select
from sqlalchemy.dialects import postgresql  # NOQA: F401
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, load_only, selectinload

from app.core.config.project_config import settings
from app.core.exceptions import AppBaseException
from app.core.repositories.chunk_repository import ChunkRepository
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.repositories.vllm_repository import VllmRepository
from app.core.repositories.watermark_repository import WatermarkRepository
from app.core.types import ModelType
from app.core.utils.alchemy_utils import aggregate_rows_to_string, get_field_list
from app.support import (
    Drink,
    DrinkFood,
    DrinkVarietal,
    Food,
    Item,
    Producer,
    Region,
    Site,
    Subcategory,
    Subregion,
    Superfood,
    Varietal,
)


class DrinkRepository(VllmRepository, ChunkRepository, WatermarkRepository, Repository):
    model = Drink
    field_separator = settings.field_separator

    @classmethod
    def varietal_agg(cls, outer_drink):
        return (
            select(
                aggregate_rows_to_string(
                    Varietal, row_sep=cls.field_separator, group_sep=cls.field_separator
                )
            )
            .select_from(DrinkVarietal)
            .join(Varietal, DrinkVarietal.varietal_id == Varietal.id)
            .where(DrinkVarietal.drink_id == outer_drink.id)
            # .join(Drink, DrinkVarietal.drink_id == Drink.id)
            # .where(Drink.id == drink_id)
            .scalar_subquery()
            .label("varietal_text")
        )

    @classmethod
    def food_agg(cls, outer_drink):
        return (
            select(
                aggregate_rows_to_string(
                    Food, row_sep=cls.field_separator, group_sep=cls.field_separator
                )
            )
            .select_from(DrinkFood)
            .join(Food, DrinkFood.food_id == Food.id)
            .outerjoin(Superfood, Food.superfood_id == Superfood.id)
            .where(DrinkFood.drink_id == outer_drink.id)
            # .join(Drink, DrinkFood.drink_id == Drink.id)
            # .where(Drink.id == drink_id)
            .scalar_subquery()
            .label("food_text")
        )

    # ------ OVERRIDED METHODS ---------
    @classmethod
    def get_item_drink(cls, id: int):
        return select(Item.id, Item.drink_id).where(Item.drink_id == id)

    @classmethod
    def where_item_ids(cls, id: int) -> List:
        """
        условие отбора item.ids
        применение select(Item.id, Item.drink_id).where(*where_item_ids)
        перегрузить для нужных моделей
        """
        where_dict = {Item.drink_id: id}
        return [column == value for column, value in where_dict.items()]

    @classmethod
    def get_selectin(cls):
        return (
            selectinload(Drink.site)
            .selectinload(Site.subregion)
            .selectinload(Subregion.region)
            .selectinload(Region.country),
            selectinload(Drink.subcategory).selectinload(Subcategory.category),
            selectinload(Drink.sweetness),
            selectinload(Drink.food_associations)
            .selectinload(DrinkFood.food)
            .options(load_only(Food.id, Food.name, Food.superfood_id))  # -------
            .selectinload(Food.superfood),
            selectinload(Drink.varietal_associations).selectinload(
                DrinkVarietal.varietal
            ),
            selectinload(Drink.source),
            selectinload(Drink.producer).selectinload(Producer.producertitle),
            selectinload(Drink.parcel),
            selectinload(Drink.designation),
            selectinload(Drink.classification),
            selectinload(Drink.vintageconfig),
        )

    @classmethod
    def get_query(cls) -> Select:
        """Добавляем загрузку связи с relationships
        Обратить внимание! для последовательной загрузки использовать точку.
        параллельно запятая
        """
        return select(cls.model).options(*cls.get_selectin())

    @classmethod
    def get_short_query(cls, field1: tuple = ("id", "title", "subtitle")) -> Select:
        """
        Возвращает список модели только с нужными полями остальные None
        - использовать для list_view и вообще где только можно.
        для моделей с зависимостями - переопределить
        """
        model = cls.model
        fields = get_field_list(model, starts=field1)
        return select(model).options(load_only(*fields))

    @classmethod
    def get_joined(cls, drink_ids) -> Select:
        return (
            select(Drink)
            .where(Drink.id.in_(drink_ids))
            .options(
                joinedload(Drink.site)
                .joinedload(Site.subregion)
                .joinedload(Subregion.region),
                joinedload(Drink.subcategory).joinedload(Subcategory.category),
                joinedload(Drink.sweetness),
                joinedload(Drink.food_associations)
                .joinedload(DrinkFood.food)
                .joinedload(Food.superfood),
                joinedload(Drink.varietal_associations).joinedload(
                    DrinkVarietal.varietal
                ),
                joinedload(Drink.source),
                joinedload(Drink.producer).joinedload(Producer.producertitle),
                joinedload(Drink.parcel),
                joinedload(Drink.designation),
                joinedload(Drink.classification),
                joinedload(Drink.vintageconfig),
            )
        )

    # -----------------------
    @classmethod
    async def search_in_main_table(
        cls,
        search_str: str,
        session: AsyncSession,
        skip: int = None,
        limit: int = None,
        category_enum: str = None,
        country_enum: str = None,
    ) -> Optional[List[ModelType]]:
        """Поиск по всем заданным текстовым полям основной таблицы
        Gроверить и удалить НЕ ИСПОЛЬЗХУЕТСЯ
        """
        try:
            query = cls.get_query()

            # Apply category filter if provided
            if category_enum:
                from app.support.subcategory.model import Subcategory
                from app.support.category.model import Category
                from app.core.utils.alchemy_utils import create_enum_conditions

                category_cond = create_enum_conditions(Category, category_enum)
                query = (
                    query.join(Drink.subcategory)
                    .join(Subcategory.category)
                    .where(category_cond)
                )

            # Apply country filter if provided
            if country_enum:
                from app.support.country.model import Country
                from app.support.region.model import Region
                from app.support.subregion.model import Subregion
                from app.core.utils.alchemy_utils import create_enum_conditions

                country_cond = create_enum_conditions(Country, country_enum)
                query = (
                    query.join(Drink.site)
                    .join(Site.subregion)
                    .join(Subregion.region)
                    .join(Region.country)
                    .where(country_cond)
                )

            # Apply search filter if provided
            if search_str:
                from app.core.utils.alchemy_utils import create_search_conditions2

                search_cond = create_search_conditions2(Drink, search_str)
                query = query.where(search_cond)

            # Get total count
            count_query = select(func.count()).select_from(query.subquery())
            count_result = await session.execute(count_query)
            total = count_result.scalar()

            if total == 0:
                return [], 0

            # Apply pagination
            if skip is not None:
                query = query.offset(skip)
            if limit is not None:
                query = query.limit(limit)

            result = await session.execute(query)
            records = result.scalars().all()

            return records, total
        except Exception as e:
            raise AppBaseException(
                message=f"search_in_main_table.error; {str(e)}", status_code=404
            )

    @classmethod
    async def search(
        cls,
        search: str,
        skip: int,
        limit: int,
        session: AsyncSession,
    ) -> tuple:
        """
        Поиск по всем заданным текстовым полям основной таблицы
        """
        try:
            model = cls.model
            from app.core.config.project_config import settings

            langs = settings.lang_suffixes
            logger.warning(langs)
            query = cls.get_short_query(model)
            # compiled = query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
            # logger.warning(str(compiled))
            fields = ["title", "subtitle"]
            search = f"%{search}%"
            conditions = [
                getattr(model, f"{key}{lang}").ilike(search)
                for key in fields
                for lang in langs
            ]
            query = query.where(or_(*conditions))
            total = await cls.get_count(query, session)
            if total == 0:
                return [], 0
            query = query.order_by("title").offset(skip).limit(limit)
            # compiled = query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
            # logger.warning(str(compiled))
            response = await session.execute(query)
            ids = [instance.id for instance in response.scalars().all()]
            result = await cls.get_by_ids(ids, session)
            return result if result else [], total
        except Exception as e:
            raise AppBaseException(
                message=f"core.repository.error: {str(e)}", status_code=404
            )

    @classmethod
    def get_filter(cls, data: dict) -> List:
        """
        создание фильтра по составным индексам для Drink
        override core method
        СОГЛАШЕНИЕ: индекс составной функционаьный состоит из
        "title",
        "subtitle",
        "producer_id",
        "site_id",
        "parcel_id",
        "lwin",
        "anno",
        "display_name",
        """
        filter: list = []
        # 0.0. список полей входящих в уникальный индекс
        unique_fields = (
            "title",
            "subtitle",
            "producer_id",
            "site_id",
            "parcel_id",
            "lwin",
            "anno",
            "display_name",
        )
        # 0.1. поиск имени простого поля из составного индекса
        for field_name in unique_fields:
            field: Column = getattr(cls.model, field_name)
            value = data.get(field_name, None)
            if value is None:
                filter.append(field.is_(None))
            else:
                filter.append(field == value)
        # 0.2. создание фильтра по фунциональному индексу
        # Этого пока нет но нужно добавить для тестовых полей - структуру см в core
        return filter


def get_drink_search_expression(cls):
    """
    для поиска по триграммному индексу

    """
    return (
        func.coalesce(cls.title, "")
        + " "
        + func.coalesce(cls.title_ru, "")
        + " "
        + func.coalesce(cls.title_fr, "")
        + " "
        + func.coalesce(cls.subtitle, "")
        + " "
        + func.coalesce(cls.subtitle_ru, "")
        + " "
        + func.coalesce(cls.subtitle_fr, "")
        + " "
        + func.coalesce(cls.description, "")
        + " "
        + func.coalesce(cls.description_ru, "")
        + " "
        + func.coalesce(cls.description_fr, "")
        + " "
        + func.coalesce(cls.recommendation, "")
        + " "
        + func.coalesce(cls.recommendation_ru, "")
        + " "
        + func.coalesce(cls.recommendation_fr, "")
        + " "
        + func.coalesce(cls.madeof, "")
        + " "
        + func.coalesce(cls.madeof_ru, "")
        + " "
        + func.coalesce(cls.madeof_fr, "")
    )
