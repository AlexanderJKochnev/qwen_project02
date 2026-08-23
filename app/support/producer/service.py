# app/support/producer/service.py
from typing import Type

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.services.service import Service
from app.core.types import ModelType
from app.support.producer.model import Producer, ProducerTitle
from app.support.producer.repository import ProducerRepository, ProducerTitleRepository
from app.support.producer.schemas import ProducerCreateRelation, ProducerRead


class ProducerTitleService(Service):
    default: list = ["name"]
    model = ProducerTitle
    repository = ProducerTitleRepository


class ProducerService(Service):
    default: list = ["name", "producertitle_id"]
    model = Producer
    repository = ProducerRepository

    @classmethod
    async def create_relation(
        cls,
        data: ProducerCreateRelation,
        session: AsyncSession,
        **kwargs
    ) -> Type[ModelType]:
        kwargs["parent"] = "producertitle"
        kwargs["parent_repo"] = ProducerTitleRepository
        kwargs["parent_model"] = ProducerTitle
        kwargs["parent_service"] = ProducerTitleService
        return await super().create_relation(data, session, **kwargs)
