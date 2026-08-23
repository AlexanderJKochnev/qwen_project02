# app.support.parcel.service.py
from typing import Type

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.services.service import Service
from app.core.types import ModelType
from app.support.parcel.repository import SiteRepository, ParcelRepository  # noqa: F401
from app.support.subregion.service import SubregionService
from app.support.subregion.repository import SubregionRepository
from app.support.subregion.model import Subregion
from app.support.parcel.model import Parcel, Site
from app.support.parcel.schemas import SiteCreate, SiteCreateRelation, SiteRead


class ParcelService(Service):
    default: list = ["name"]
    model = Parcel
    repository = ParcelRepository


class SiteService(Service):
    default: list = ["name", "subregion_id"]
    model = Site
    repository = SiteRepository

    @classmethod
    async def create_relation(
        cls,
        data: SiteCreateRelation,
        session: AsyncSession,
        **kwargs
    ) -> Type[ModelType]:
        kwargs["parent"] = "subregion"
        kwargs["parent_repo"] = SubregionRepository
        kwargs["parent_model"] = Subregion
        kwargs["parent_service"] = SubregionService
        return await super().create_relation(data, session, **kwargs)
