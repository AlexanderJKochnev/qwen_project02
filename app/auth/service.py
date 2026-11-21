# app.auth.service.py
from typing import Dict, List, Tuple

from fastapi import BackgroundTasks
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.auth.models import User
from app.auth.repository import UserRepository
from app.auth.schemas import UserCreate, UserInDB, UserUpdate
from app.core.services.service import Service


class UserService(Service):
    repository = UserRepository

    @classmethod
    async def get_or_create(
        cls,
        data: UserCreate,
        session: AsyncSession,
        default: List[str] = None,
        **kwargs,
    ) -> Tuple[User, bool]:
        try:
            data_dict = data.model_dump(exclude_unset=True)
            filter = {
                key: val
                for key, val in data_dict.items()
                if key in ("username", "email")
            }
            response = await cls.repository.get_by_username(filter, session)
            if response is not None:
                return response, False  # запись существует
            else:
                verified_data = UserInDB(**data_dict)
                data = User(**verified_data.model_dump())
                result: User = await cls.repository.create(data, session)
                return result, True
        except Exception as e:
            print(f"UserService.get_or_create: {e}")

    @classmethod
    async def patch(
        cls,
        request: Request,
        id: int,
        data: UserUpdate,
        background_tasks: BackgroundTasks,
        session: AsyncSession,
    ) -> Dict:
        data_dict = data.model_dump(exclude_unset=True)
        verified_data = UserInDB(**data_dict)
        result = await super().patch(
            id, request, verified_data.model_dump(), background_tasks, session
        )
        return result

    @classmethod
    async def change_password(
        cls,
        user: str,
        current_password: SecretStr,
        new_password: SecretStr,
        repeat_password: SecretStr,
        session: AsyncSession,
    ):
        """
        смена пароля
        нужно угадать
        """
        user_dict = cls.repository.get_by_field_v2({"username": user}, session)
        if not user_dict:
            raise Exception
