# app.core.services.image_service.py
"""
    mixin for service layer of models with images
"""
from app.core.config.database.seaweed_async import get_swfs
from app.core.repositories.seaweed_repository import SeaweedRepository
from app.dependencies import get_clickhouse_repository_factory


class ImageService:
    """
        тестируем методы в SeaweedsService затем переносим сюда
    """
    fs = get_swfs()  # Вызываем ту же функцию, что используется в Depends
    click_repo_factory = get_clickhouse_repository_factory()
    click_repo = click_repo_factory.for_table('images_metadata')
    seaweed_repo = SeaweedRepository

    async def hash_exists(self, source_hash: int) -> tuple | None:
        """
            проверка - существует ли уже изображение если до возвращает fis fid_thumb
        """
        res: dict = await self.click_repo.get_by_id(
            'data_hash', source_hash, ['fid', 'fid_thumb', 'tags']
        )
        if res:  # изображение с этим хэшем уже есть - просто возвращаем его без создания нового
            fid, fid_thumb, tags = res.values()
            return fid, fid_thumb
        return None
