# app/auth/repository.py
"""
UserRepository
"""

from loguru import logger
from passlib.context import CryptContext
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.types import ModelType

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


class UserRepository(Repository):
    model: ModelType = User

    @classmethod
    def get_query(cls):
        return select(User)

    @classmethod
    def verify_password(cls, plain_password: str, hashed_password: str) -> bool:
        return pwd_context.verify(plain_password, hashed_password)

    @classmethod
    def get_password_hash(cls, password: str) -> str:
        return pwd_context.hash(password)

    @classmethod
    async def authenticate(
        cls, username: str, password: str, session: AsyncSession
    ) -> User | None:
        stmt = select(User).where(User.username == username)
        result = await session.execute(stmt)
        logger.warning(f"authenticate")
        user = result.scalar_one_or_none()

        if not user or not cls.verify_password(password, user.hashed_password):
            return None
        return user

    @classmethod
    async def create(cls, obj: User, session) -> User:
        session.add(obj)
        await session.flush()
        await session.refresh(obj)
        return obj

    @classmethod
    async def get_superuser_by_username(cls, username: str, session: AsyncSession):
        from sqlalchemy import select

        stmt = select(User).where(
            User.username == username,
            User.is_superuser == True,  # NOQA: E712
            User.is_active == True,
        )  # NOQA: E712
        result = await session.execute(stmt)
        logger.warning(f"get_superuser_by_username")
        return result.scalar_one_or_none()

    @classmethod
    async def get_by_username(cls, filter: dict, session: AsyncSession):
        """поиск в базе данных совпадений по username или email"""
        try:
            model = cls.model
            conditions = []
            for key, value in filter.items():
                column = getattr(model, key)
                if value is None:
                    conditions.append(column.is_(None))
                else:
                    conditions.append(column == value)
            stmt = select(model).where(or_(*conditions)).limit(1)
            result = await session.execute(stmt)
            logger.warning("auth.repository.get_by_username")
            return result.scalar_one_or_none()
        except Exception as e:
            raise Exception(f"get_by_username.error: {e}")
