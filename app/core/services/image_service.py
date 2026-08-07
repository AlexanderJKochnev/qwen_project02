# app.core.services.image_service.py
"""
    mixin for service layer of models with images
"""
# from app.core.config.database.seaweed_async import get_swfs
from app.core.repositories.seaweed_repository import SeaweedRepository
from app.dependencies import get_clickhouse_repository_factory, get_swfs


class ImageService:
    """
        тестируем методы в SeaweedsService затем переносим сюда
    """
    # fs = get_swfs()
    # click_repo_factory = get_clickhouse_repository_factory()
    # click_repo = click_repo_factory.for_table('images_metadata')
    # seaweed_repo = SeaweedRepository
    pass
