# app.support.subregion.service.py
from typing import Type

from sqlalchemy.ext.asyncio import AsyncSession
from app.core.services.service import Service
from app.core.types import ModelType
from app.support.country.repository import CountryRepository
from app.support.country.service import CountryService
from app.support.subregion.schemas import (
    SubregionCreate,
    SubregionCreateRelation,
    SubregionRead,
)
from app.support.region.repository import RegionRepository
from app.support.region.service import RegionService
from app.support.subregion.repository import SubregionRepository
from app.support import Region, Subregion


class SubregionService(Service):
    default: list = ["name", "region_id"]
    model = Subregion
    repository = SubregionRepository

    @classmethod
    async def create_relation(
        cls, data: SubregionCreateRelation, session: AsyncSession, **kwargs
    ) -> Type[ModelType]:
        kwargs["parent"] = "region"
        kwargs["parent_repo"] = RegionRepository
        kwargs["parent_model"] = Region
        kwargs["parent_service"] = RegionService
        return super().create_relation(data, session, **kwargs)
