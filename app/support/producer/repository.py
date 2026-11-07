# app.support.producer.repository.py

"""
producer section
"""

from typing import List

from sqlalchemy import select
from sqlalchemy.orm import joinedload, load_only

from app.core.repositories.sqlalchemy_repository import HandbookRepository
from app.core.utils.alchemy_utils import get_field_list
from app.support.producer.model import Producer, ProducerTitle
from app.support import Drink, Item


class ProducerTitleRepository(HandbookRepository):
    model = ProducerTitle

    @classmethod
    def get_item_drink(cls, id: int):
        return select(Item.id, Item.drink_id).where(
            Drink.id == Item.drink_id,
            Drink.producer_id == Producer.id,
            Producer.producertitle_id == id,
        )

    @classmethod
    def where_item_ids(cls, id: int) -> List:
        where_dict = {
            Drink.id: Item.drink_id,
            Drink.producer_id: Producer.id,
            Producer.producertitle_id: id,
        }
        return [column == value for column, value in where_dict.items()]


class ProducerRepository(HandbookRepository):
    model = Producer

    @classmethod
    def get_item_drink(cls, id: int):
        return select(Item.id, Item.drink_id).where(
            Drink.id == Item.drink_id, Drink.producer_id == id
        )

    @classmethod
    def where_item_ids(cls, id: int) -> List:
        where_dict = {Drink.id: Item.drink_id, Drink.producer_id: id}
        return [column == value for column, value in where_dict.items()]

    @classmethod
    def get_query(cls):
        # Добавляем загрузку связи с relationships
        return select(Producer).options(joinedload(Producer.producertitle))

    @classmethod
    def get_short_query(cls, field1: tuple = ("id", "name", "producertitle_id")):
        """
        Возвращает список модели только с нужными полями остальные None
        - использовать для list_view и вообще где только можно.
        для моделей с зависимостями - переопределить
        """
        model = cls.model
        fields = get_field_list(model, starts=field1)
        # subcat = get_field_list(ProducerTitle, starts=field1)
        return select(model).options(load_only(*fields))
        # return select(model).options(
        #     joinedload(model.producertitle).load_only(*subcat), load_only(*fields)
        # )
