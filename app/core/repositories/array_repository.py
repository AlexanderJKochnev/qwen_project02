# app.core.repository.array_repository.py
"""
методы SQLAlchemy repository для работы с полями  ARRAY[]
"""

from typing import List, Tuple
from sqlalchemy import update, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.repositories.sqlalchemy_repository import Repository
from app.core.utils.alchemy_utils import print_raw
from app.core.utils.common_utils import getter
from app.core.types import ModelType
from loguru import logger  # noqa: F401


class ArrayRepository:
    """
    dict_list = result.mappings().all()  список словарей
    one_row_dict = result.mappings().first()  один словарь
    one_row_dict = result.mappings().one_or_none()  один словарь или ничего !
    1. get_array
    2. add array to the end
    3. replace all array
    4. delete all array
    5. add array first
    6... mutable array methods
    """

    model: ModelType

    @classmethod
    async def _get_array_(cls, id: int, arrayName: str, session: AsyncSession) -> List:
        """получение instance только с полем массива"""
        model = cls.model
        field = getter(model, arrayName)
        result = await session.execute(select(field).where(model.id == id))
        if not result:
            return []
        # return res.get(arrayName) or []
        res: List | None = result.scalar_one_or_none()
        return res

    @classmethod
    async def _set_array_(
        cls,
        id: int,
        arrayName: str,
        values: List[str],
        session: AsyncSession,
    ):
        """сохранение значения в поле массива"""
        model = cls.model
        logger.critical(f"{arrayName=} ==================")
        logger.critical(f"{values=} ==================")
        try:
            stmt = update(model).where(model.id == id).values(**{arrayName: values})
            print_raw(stmt)
            await session.execute(stmt)
            await session.commit()
        except Exception as e:
            logger.error(e)
            raise Exception

    @classmethod
    async def get_array_by_id(
        cls, id: int, arrayName: str, session: AsyncSession
    ) -> List[str]:
        """получение массива по id"""
        return await cls._get_array_(id, arrayName, session)

    @classmethod
    async def add_to_array(
        cls,
        id: int,
        new_elements: Tuple[str, str],
        arrayName: str,
        session: AsyncSession,
        save: bool = True,
    ) -> list:
        """
        Добавление элементов в конец массива
        id:             id записи
        new_elements:   добавляемые элементы
        model:          модель
        arrayName:      имя поля
        """
        array_list: List[str] = await cls._get_array_(id, arrayName, session) or []
        array_list.extend(new_elements)
        if save:
            await cls._set_array_(id, arrayName, array_list, session)
        return array_list

    @classmethod
    async def add_first_to_array(
        cls,
        id: int,
        new_elements: Tuple[str, str],
        arrayName: str,
        session: AsyncSession,
        save: bool = True,
    ) -> list:
        """
        Добавление элементов в начало массива - существующие элементы сдвигаются
        id:             id записи
        new_elements:   добавляемые элементы
        model:          модель
        arrayName:      имя поля
        """
        new_elements: list = list(new_elements)
        array_list: List[str] = await cls._get_array_(id, arrayName, session) or []
        new_elements.extend(array_list)
        if save:
            await cls._set_array_(id, arrayName, new_elements, session)
        return new_elements

    @classmethod
    async def clear_array_by_id(
        cls, id: int, arrayName: str, session: AsyncSession
    ) -> List[str]:
        """очистка массива по id"""
        await cls._set_array_(id, arrayName, [], session)
        return await cls._get_array_(id, arrayName, session)

    @classmethod
    async def replace_array(
        cls,
        id: int,
        new_elements: list[str],
        arrayName: str,
        session: AsyncSession,
    ) -> list:
        """
        замена всех элементов в массиве
        id:             id записи
        new_elements:   добавляемые элементы
        model:          модель
        arrayName:      имя поля
        """
        await cls._set_array_(id, arrayName, new_elements, session)
        return new_elements

    @classmethod
    async def del_by_index_array(
        cls,
        id: int,
        pos: int,
        arrayName: str,
        session: AsyncSession,
        block: int = 2,
    ) -> list:
        """
        удаление элемента по индексу
        id:             id записи
        pos:            позиция элемента
        model:          модель
        arrayName:      имя поля
        block:          количество удаляемых элементов (в seaweed это пара: полные изо и его thumb
        """
        array_list: List[str] = await cls._get_array_(id, arrayName, session)
        if len(array_list) > 0 and pos <= len(array_list) - block:
            del array_list[pos : pos + block]
            await cls._set_array_(id, arrayName, array_list, session)
        return array_list

    @classmethod
    async def swap_by_index_array(
        cls,
        id: int,
        pos1: int,
        pos2: int,
        arrayName: str,
        session: AsyncSession,
        block: int = 2,
    ) -> list:
        """
        поменять два элемента местами
        id:             id записи
        new_elements:   добавляемые элементы
        model:          модель
        arrayName:      имя поля
        """
        a, b, n = pos1, pos2, block
        array_list: List[str] = await cls._get_array_(id, arrayName, session)
        if a + n <= b or b + n <= a:
            # Самый быстрый обмен срезов
            array_list[a : a + n], array_list[b : b + n] = (
                array_list[b : b + n],
                array_list[a : a + n],
            )
            await cls._set_array_(id, arrayName, array_list, session)
        else:
            logger.warning("Операция отменена: части списка пересекаются!")
        return array_list

    @classmethod
    async def replace_by_index_array(
        cls,
        id: int,
        pos: int,
        newdata: list | str,
        arrayName: str,
        session: AsyncSession,
        block: int = 2,
    ) -> list:
        """
        замена блока элеиментов новыми
        id:             id записи
        new_elements:   добавляемые элементы
        model:          модель
        arrayName:      имя поля
        """
        array_list: List[str] = await cls._get_array_(id, arrayName, session)
        if isinstance(newdata, str):
            newdata = [newdata]
        if len(newdata) < block:
            newdata += [None] * (block - len(newdata))
        array_list[pos : pos + block] = newdata
        await cls._set_array_(id, arrayName, array_list, session)
        return array_list


class SetArrayRepository(Repository):
    """
    РЕПОЗИТОРИЙ ДЛЯ Set(Any) полей
    """

    model: ModelType

    @classmethod
    async def set_add(cls, session: AsyncSession, instance, data: dict):
        """
        update set field
        """
        pass
