# app.core.types.py
from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar


if TYPE_CHECKING:
    # from app.core.repositories.sqlalchemy_repository import Repository  # noqa: F401
    from app.core.models.base_model import Base  # noqa: F401

# models
ModelType = TypeVar("ModelType", bound="Base")
# repositories

# services

# routers
