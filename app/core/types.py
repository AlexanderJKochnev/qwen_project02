# app.core.types.py
from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar


if TYPE_CHECKING:
    from app.core.repositories.sqlalchemy_repository import Repository  # noqa: F401
    from app.core.models.base_model import Base  # noqa: F401
    from app.core.schemas.base import BaseModel, CreateResponse, CreateSchema, ReadSchema, UpdateSchema  # noqa: F401

# models
ModelType = TypeVar("ModelType", bound="Base")
# repositories

# services

# routers

# schemas
TCreateSchema = TypeVar("TCreateSchema", bound=CreateSchema)
TUpdateSchema = TypeVar("TUpdateSchema", bound=UpdateSchema)
TReadSchema = TypeVar("TReadSchema", bound=ReadSchema)
TCreateResponse = TypeVar("TCreateResponse", bound=CreateResponse)
TBaseSchema = TypeVar("TBaseSchema", bound=BaseModel)




# ModelType = Type[DeclarativeBase]

""" Применяем MutableSet.as_mutable к типу ARRAY
    после этого с ними можно работать как с обычными списками сетами append, extend, remove
    се что ниже не используется - проверить!
"""
# SetArrayType = MutableSet.as_mutable(ARRAY(String))
# ListArrayType = MutableList.as_mutable(ARRAY(String))
