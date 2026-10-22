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

from sqlalchemy import func, Select, Update, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.types import ModelType
from app.core.utils.watermark import add_wtm, MARKERS_STR, STATUS_MARKERS


class WatermarkRepository:
    model: Type[ModelType]
    clear_zwnj = "".join(MARKERS_STR)  # all watermarks in str

    @staticmethod
    def __get_watermarks__(watermark: Union[str, List[str]]) -> List[str]:
        """получение списка watermarks по имени"""
        if not isinstance(watermark, List):
            watermark: List = [watermark]
        return [val for key, val in STATUS_MARKERS.items() if key in watermark]

    @staticmethod
    def __get_one_watermark__(watermark: str) -> str:
        return STATUS_MARKERS.get(watermark)

    @classmethod
    def __get_fields__(
        cls,
        fields_name: Union[
            str, List[str], InstrumentedAttribute, List[InstrumentedAttribute]
        ],
    ) -> List[Union[InstrumentedAttribute]]:
        """
        получение полей по имени
        InstrumentedAttribute
        """
        if not isinstance(fields_name, List):
            fields_name = [fields_name]
        result: List = []
        for item in fields_name:
            if isinstance(item, InstrumentedAttribute):
                result.append(item)
            else:
                result.append(getattr(cls.model, item))
        return result
        # return [field for item in fields_name if (field := getattr(cls.model, item))]

    @classmethod
    async def add_watermark(
        cls,
        ids: List[int],
        watermark: str,
        session: AsyncSession,
        fields_name: Union[
            str, List[str], InstrumentedAttribute, List[InstrumentedAttribute]
        ],
    ) -> int:
        """
        добавление watermark
        """
        if not ids:
            return 0
        wtm: str = cls.__get_one_watermark__(watermark)
        fields: List[InstrumentedAttribute] = cls.__get_fields__(fields_name)
        model = cls.model
        values: dict = {
            field: func.concat(func.rtrim(field, cls.clear_zwnj), wtm)
            for field in fields
        }
        query: Update = (
            update(model)
            .where(model.id.in_(ids))
            .values(values)
            .execution_options(synchronize_session=False)
        )
        result = await session.execute(query)
        rowcount = result.rowcount()
        await session.commit()
        return rowcount

    @classmethod
    async def remove_watermark(
        cls,
        ids: List[int],
        watermark: str,
        session: AsyncSession,
        fields_name: Union[
            str, List[str], InstrumentedAttribute, List[InstrumentedAttribute]
        ],
    ) -> int:
        """
        удаление заданной watermark
        """
        if not ids:
            return 0
        wtm: str = cls.__get_one_watermark__(watermark)
        fields: List[InstrumentedAttribute] = cls.__get_fields__(fields_name)
        model = cls.model
        values: dict = {field: func.rtrim(field, wtm) for field in fields}
        query: Update = (
            update(model)
            .where(model.id.in_(ids))
            .values(values)
            .execution_options(synchronize_session=False)
        )
        result = await session.execute(query)
        rowcount = result.rowcount()
        await session.commit()
        return rowcount

    @classmethod
    async def remove_all_watermark(
        cls,
        ids: List[int],
        session: AsyncSession,
        fields_name: Union[
            str, List[str], InstrumentedAttribute, List[InstrumentedAttribute]
        ],
    ) -> int:
        """
        удаление всех watermark
        """
        if not ids:
            return 0
        fields: List[InstrumentedAttribute] = cls.__get_fields__(fields_name)
        model = cls.model
        values: dict = {field: func.rtrim(field, cls.clear_zwnj) for field in fields}
        query: Update = (
            update(model)
            .where(model.id.in_(ids))
            .values(values)
            .execution_options(synchronize_session=False)
        )
        result = await session.execute(query)
        rowcount = result.rowcount()
        await session.commit()
        return rowcount

    @classmethod
    async def search_watermark(
        cls,
        session: AsyncSession,
        watermark: Union[str, List[str]],
        fields_name: Union[
            str, List[str], InstrumentedAttribute, List[InstrumentedAttribute]
        ],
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
        fields_name: Union[
            str, List[str], InstrumentedAttribute, List[InstrumentedAttribute]
        ],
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
