# app.core.repository.watermark_repository.py
"""
операции с watermark
(watermark устанаволиваются в конце текстовой записи там где это необходимо
применяемые watermark
# WATERMARKS
# ai generated translate
WATERMARK=200B
# aproved translate lemmatized and added to glossary
WATERMARK_LEMMA=200C
# third watermark /reserved
WATERMARK_THIRD=200D
"""

from typing import List, Type, Union

from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.types import ModelType
from app.core.utils.watermark import add_wtm, MARKERS_STR, STATUS_MARKERS


class WatermarkRepository:
    model: Type[ModelType]

    @staticmethod
    def __get_watermarks__(watermark: Union[str, List[str]]) -> List[str]:
        """получение watermarks по имени"""
        if not isinstance(watermark, List):
            watermark: List = [watermark]
        return [val for key, val in STATUS_MARKERS.items() if key in watermark]

    @classmethod
    def __get_fields__(
        cls, fields_name: Union[str, List[str]]
    ) -> List[Union[InstrumentedAttribute]]:
        """
        получение полей по имени
        """
        if isinstance(fields_name, str):
            fields_name = [fields_name]
        return [field for item in fields_name if (field := getattr(cls.model, item))]

    @classmethod
    async def add_watermark(
        cls, ids: List[int], watermark: str, session: AsyncSession, field
    ):
        """
        добавление watermark
        """
        pass

    @classmethod
    async def remove_watermark(
        cls, ids: List[int], watermark: str, session: AsyncSession, field
    ):
        """
        добавление watermark
        """
        pass

    @classmethod
    async def remove_all_watermark(cls, ids: List[int], session: AsyncSession, field):
        """
        добавление watermark
        """
        pass

    @classmethod
    async def search_watermark(
        cls,
        session: AsyncSession,
        watermark: Union[str, List[str]],
        fields_name: Union[str, List[str]],
    ) -> List[int]:
        """
        watermark - одна или несколько watermarks
        fields_name - имя поля/нескольких полей
        получение ids  with watermark
        where(
                ~field_destin.endswith(cls.lemma_watermark),
                ~field_destin.endswith(cls.watermark),
            )
        """
        wtms: List[str] = cls.__get_watermarks__(watermark)
        fields: List[InstrumentedAttribute] = cls.__get_fields__(fields_name)
        filter = [field.endswith(wtm) for field in fields for wtm in wtms]
        query = Select(cls.model.id).where(*filter).order_by(cls.model.id)
        response = await session.scalars(query)
        return response.all()

    @classmethod
    async def search_no_mark(
        cls,
        session: AsyncSession,
        watermark: Union[str, List[str]],
        fields_name: Union[str, List[str]],
    ) -> List[int]:
        """
        получение ids without watermark
        """
        wtms: List[str] = cls.__get_watermarks__(watermark)
        fields: List[InstrumentedAttribute] = cls.__get_fields__(fields_name)
        filter = [~field.endswith(wtm) for field in fields for wtm in wtms]
        filter2 = [field.is_not(None) for field in fields]
        query = Select(cls.model.id).where(*filter, *filter2).order_by(cls.model.id)
        response = await session.scalars(query)
        return response.all()
