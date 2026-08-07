# app.core.services.image_service.py
"""
    mixin for service layer of models with images
"""
from app.core.config.database.seaweed_async import SeaweedFSManager
from app.core.repositories.clickhouse_repository import ClickHouseRepositoryFactory
# from app.core.config.database.seaweed_async import get_swfs
from app.core.repositories.seaweed_repository import SeaweedRepository
from app.dependencies import get_clickhouse_repository_factory, get_swfs
from fastapi import Request


class ImageService:
    """
        тестируем методы в SeaweedsService затем переносим сюда
    """
    seaweed_repo = SeaweedRepository

    @classmethod
    def click_repo(cls, request: Request):
        click_repo_factory: ClickHouseRepositoryFactory = get_clickhouse_repository_factory(request)
        return click_repo_factory.for_table('images_metadata')

    @classmethod
    def get_fs(cls, request: Request) -> SeaweedFSManager:
        return get_swfs(request),
