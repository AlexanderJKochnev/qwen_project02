# app/support/drink/drink_food_repo.py
from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.models.base_model import get_model_by_name
from app.core.types import ModelType


class DrinkFoodRepository:
    food_model: ModelType = get_model_by_name("Food")
    drink_model: ModelType = get_model_by_name("Drink")
    drink_food_model: ModelType = get_model_by_name("DrinkFood")

    @classmethod
    async def get_drink_with_foods(cls, drink_id: int, session: AsyncSession):
        result = await session.execute(
            select(cls.drink_model)
            .where(cls.drink_model.id == drink_id)
            .options(
                selectinload(cls.drink_model.food_associations).joinedload(
                    cls.drink_food_model.food
                )
            )
        )
        return result.scalar_one_or_none()

    @classmethod
    async def get_food_with_drinks(cls, food_id: int, session: AsyncSession):
        result = await session.execute(
            select(cls.food_model)
            .where(cls.food_model.id == food_id)
            .options(
                selectinload(cls.food_model.drink_associations).joinedload(
                    cls.drink_food_model.drink
                )
            )
        )
        return result.scalar_one_or_none()

    @classmethod
    async def add_food_to_drink(
        cls, drink_id: int, food_id: int, session: AsyncSession
    ):
        association = cls.drink_food_model(drink_id=drink_id, food_id=food_id)
        session.add(association)
        await session.commit()
        # await self.session.refresh()
        return association

    @classmethod
    async def remove_food_from_drink(
        cls, drink_id: int, food_id: int, session: AsyncSession
    ) -> bool:
        try:
            stmt = select(cls.drink_food_model).where(
                cls.drink_food_model.drink_id == drink_id,
                cls.drink_food_model.food_id == food_id,
            )
            result = await session.execute(stmt)
            association = result.scalar_one_or_none()
            if association:
                await session.delete(association)
                await session.commit()
                return True
        except Exception:
            return False

    @classmethod
    async def set_drink_foods(
        cls, drink_id: int, food_ids: list[int], session: AsyncSession
    ):
        """Полная замена связей (для update)"""
        # Удаляем старые - ORM Method
        # stmt = select(DrinkFood).where(DrinkFood.drink_id == drink_id).execution_options(yield_per=1000)
        # result = session.scalars(stmt).yield_per(100)
        # for obj in result:
        #     await session.delete(obj)
        # await session.commit()
        # Non-orm method альтернативный способ удаления записей - быстрее но не поддердивает ORM-логику
        try:
            await session.execute(
                delete(cls.drink_food_model).where(
                    cls.drink_food_model.drink_id == drink_id
                )
            )
            # Добавляем новые
            associations = [
                cls.drink_food_model(drink_id=drink_id, food_id=food_id)
                for food_id in food_ids
            ]
            session.add_all(associations)
            await session.commit()
            return True
        except Exception as e:
            raise Exception(
                f"ошибка при выполнении метода DrinkFoodRepository.set_drink_foods. {e}"
            )
