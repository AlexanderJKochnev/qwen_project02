# app.support.parcel.repository.py
from typing import List

from sqlalchemy import select
from sqlalchemy.orm import selectinload, joinedload, load_only
from app.core.repositories.sqlalchemy_repository import HandbookRepository
from app.core.utils.alchemy_utils import get_field_list
from app.support import Country, Site, Drink, Item, Region, Subregion, Parcel


class ParcelRepository(HandbookRepository):
    model = Parcel

    @classmethod
    def get_item_drink(cls, id: int):
        return select(Item.id, Item.drink_id).where(
            Drink.id == Item.drink_id, Drink.parcel_id == id
        )

    @classmethod
    def where_item_ids(cls, id: int) -> List:
        """
        условие отбора item.ids
        применение select(Item.id, Item.drink_id).where(*where_item_ids)
        перегрузить для нужных моделей
        """
        where_dict = {Drink.id: Item.drink_id, Drink.parcel_id: id}
        return [column == value for column, value in where_dict.items()]


class SiteRepository(HandbookRepository):
    model = Site

    @classmethod
    def get_item_drink(cls, id: int):
        return select(Item.id, Item.drink_id).where(
            Drink.id == Item.drink_id, Drink.site_id == id
        )

    @classmethod
    def where_item_ids(cls, id: int) -> List:
        where_dict = {Drink.id: Item.drink_id, Drink.site_id: id}
        return [column == value for column, value in where_dict.items()]

    @classmethod
    def get_query(cls):
        # Добавляем загрузку связи с relationships
        return select(Site).options(
            selectinload(Site.subregion)
            .selectinload(Subregion.region)
            .selectinload(Region.country)
        )

    @classmethod
    def get_short_query(
        cls,
        field1: tuple = ("id", "name", "country_id", "region_id", "subregion_id"),
    ):
        """
        Возвращает список модели только с нужными полями остальные None
        - использовать для list_view и вообще где только можно.
        для моделей с зависимостями - переопределить
        """
        model = cls.model
        fields = get_field_list(model, starts=field1)
        subcat = get_field_list(Country, starts=field1)
        tier3 = get_field_list(Region, starts=field1)
        tier4 = get_field_list(Subregion, starts=field1)
        return select(model).options(
            joinedload(model.subregion)
            .load_only(*tier4)
            .joinedload(Subregion.region)
            .load_only(*tier3)
            .joinedload(Region.country)
            .load_only(*subcat),
            load_only(*fields),
        )
