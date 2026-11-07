# app/support/subcategory/repository.py
from typing import List

from sqlalchemy import select
from sqlalchemy.orm import joinedload, load_only

from app.core.utils.alchemy_utils import get_field_list
from app.core.repositories.sqlalchemy_repository import ModelType, HandbookRepository
from app.support.subcategory.model import Subcategory
from app.support.category.model import Category
from app.support.item.model import Item
from app.support.drink.model import Drink


class SubcategoryRepository(HandbookRepository):
    model = Subcategory

    @classmethod
    def get_query(cls):
        # Добавляем загрузку связи с relationships
        return select(Subcategory).options(joinedload(Subcategory.category))

    @classmethod
    def get_short_query(cls, field1: tuple = ("id", "name", "category_id")):
        """
        Возвращает список модели только с нужными полями остальные None
        - использовать для list_view и вообще где только можно.
        для моделей с зависимостями - переопределить
        """
        model = cls.model
        fields = get_field_list(model, starts=field1)
        subcat = get_field_list(Category, starts=field1)
        return select(model).options(
            joinedload(model.category).load_only(*subcat), load_only(*fields)
        )

    @classmethod
    def get_item_drink(cls, id: int):
        return select(Item.id, Item.drink_id).where(
            Drink.id == Item.drink_id, Drink.subcategory_id == id
        )

    @classmethod
    def where_item_ids(cls, id: int) -> List:
        where_dict = {Drink.id: Item.drink_id, Drink.subcategory_id: id}
        return [column == value for column, value in where_dict.items()]
