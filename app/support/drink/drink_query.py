# app.support.drink.drink_query.py
from sqlalchemy import select, Select
from sqlalchemy.orm import joinedload, load_only, selectinload

from app.core.utils.alchemy_utils import get_field_list
from app.support.parcel.model import Site
from app.support.item.model import Item
from app.support.drink.model import Drink
from app.support.subregion.model import Subregion
from app.support.region.model import Region
from app.support.subcategory.model import Subcategory
from app.support.drink.model import DrinkFood, DrinkVarietal
from app.support.food.model import Food
from app.support.producer.model import Producer


class DrinkQuery:
    model = Drink

    @classmethod
    def get_item_drink(cls, id: int):
        return select(Item.id, Item.drink_id).where(Item.drink_id == id)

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
