# app/support/food/repository.py
from typing import List

from sqlalchemy import select
from sqlalchemy.orm import selectinload
from app.support.food.model import Food
from app.support.drink.model import DrinkFood, Drink
from app.support.item.model import Item
from app.core.repositories.sqlalchemy_repository import HandbookRepository
from app.core.types import ModelType


# FoodRepository = RepositoryFactory.get_repository(Food)
class FoodRepository(HandbookRepository):
    model = Food

    @classmethod
    def get_item_drink(cls, id: int):
        return select(Item.id, Item.drink_id).where(
            Drink.id == Item.drink_id,
            Drink.id == DrinkFood.drink_id,
            DrinkFood.food_id == id,
        )

    @classmethod
    def where_item_ids(cls, id: int) -> List:
        """
        условие отбора item.ids
        применение select(Item.id, Item.drink_id).where(*where_item_ids)
        перегрузить для нужных моделей
        """
        where_dict = {
            Drink.id: Item.drink_id,
            Drink.id: DrinkFood.drink_id,
            DrinkFood.food_id: id,
        }
        return [column == value for column, value in where_dict.items()]

    @classmethod
    def get_query(cls):
        # Добавляем загрузку связи с relationships
        return select(Food).options(
            selectinload(Food.drink_associations).joinedload(DrinkFood.drink)
        )
