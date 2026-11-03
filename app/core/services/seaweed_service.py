# app.support.seaweeds.service.py
"""
СЕРВИСНЫЙ СЛОЙ ДЛЯ SEAWEEDFS
вместо seaweed.filer используем clickhouse
поэтому на этом слое объединяются обе базы данных
seaweed: хранение и отдача по fid
clickhouse: каталог в таблице images_metadata, поиск по тегам
(в таблице images_metadata нет своего id только fid)
create
search
get
get_by_id
delete
update

"""

from typing import List, Optional, Tuple, Union

import aiohttp
from aiohttp.client_exceptions import ClientResponseError
from fastapi import Depends, HTTPException
from loguru import logger  # NOQA: F401

from app.core.config.database.click_async import ch_manager
from app.core.config.database.seaweed_async import (
    SeaweedFSManager,
    sw_manager,
)  # , get_swfs
from app.core.config.project_config import settings
from app.core.repositories.seaweed_repository import SeaweedRepository
from app.core.utils.common_utils import jprint  # noqa: F401
from app.core.utils.hashes import FastImageHasher
from app.core.utils.headers import make_meta

# from app.core.utils.headers import generate_image_headers
from app.core.utils.image_processor import ImageProcessingConfig, ImageProcessor
from app.core.utils.image_utils import image_aligning
from app.core.utils.image_utils2 import create_thumbnail, get_mime_type
from app.core.utils.image_webp import process_image_to_webp
from app.dependencies import (
    ClickHouseRepositoryFactory,
    get_clickhouse_repository_factory,
    get_swfs,
)

"""
    SeaweedService для прямого общения с SeaweedRepository
    для работы используются fid и tags (id изображений и их тэги)
    для поиска/получения изобоажений по id записи - используй методы ArrayService
"""


class SeaweedsService:
    def __init__(
        self,
        fs: Optional[any] = None,
        click_repo_factory: Optional[any] = None,
    ):
        """
        Универсальный конструктор.
        Поддерживает FastAPI Depends(SeaweedsService) и прямой вызов в воркере SeaweedsService().
        """
        # 1. Задаем SeaweedFSManager (из параметров DI или синглтона воркера)
        # 1. Задаем SeaweedFSManager (из параметров или синглтона)
        self.fs = fs if fs is not None else sw_manager

        # 2. Задаем ClickHouse репозиторий
        # Если FastAPI передал фабрику через Depends(get_clickhouse_repository_factory)
        if click_repo_factory is not None:
            self.click_repo = click_repo_factory.for_table("images_metadata")
        
        # Если вызов из воркера ИЛИ если FastAPI по какой-то причине передал None
        else:
            # Проверяем наш глобальный менеджер процессов (ch_manager)
            if ch_manager.repo_factory is not None:
                self.click_repo = ch_manager.repo_factory.for_table("images_metadata")
            else:
                # Если пулы ClickHouse вообще не инициализированы нигде в текущем процессе ОС
                raise RuntimeError(
                        "Критическая ошибка: ClickHouseRepositoryFactory не инициализирована в текущем процессе! "
                        "SeaweedFS не может работать без каталога ClickHouse. "
                        "Убедитесь, что в FastAPI (lifespan) или в ARQ (on_startup) "
                        "вызов ch_manager.connect() происходит ДО создания или использования этого сервиса."
                        )
    
    
        self.seaweed_repo = SeaweedRepository
        self.seaweed_fids = settings.IMAGE_FIELD

    async def hash_exists(self, source_hash: int) -> tuple | None:
        """
        проверка - существует ли уже изображение если до возвращает fis fid_thumb
        """
        res: dict = await self.click_repo.get_by_id(
            "data_hash", source_hash, ["fid", "fid_thumb", "tags"]
        )
        if (
            res
        ):  # изображение с этим хэшем уже есть - просто возвращаем его без создания нового
            fid, fid_thumb, tags = res.values()
            return fid, fid_thumb
        return None

    async def image_processing(self, content, type: int):
        """обработка изображения разными способами"""
        dim, size, quality = (
            settings.MAX_FULL_HEIGHT,
            settings.MAX_FILE_SIZE,
            settings.WEBP_QUALITY,
        )
        match type:
            case 1:  # PNG
                # full_data, thumb_data, meta_data
                return image_aligning(content, True, dim, size, quality)
            case 2:  # OLD WEBP
                return process_image_to_webp(
                    content=content,
                    remove_bg=True,
                    max_size_kb=settings.MAX_FILE_SIZE,
                    thumb_size=settings.MAX_THUMB_WIDTH,
                    dim=settings.MAX_FULL_HEIGHT,
                    quality=settings.WEBP_QUALITY,
                )
            case 3:  # WEBP LOSSLESS
                config_deterministic = ImageProcessingConfig(
                    max_full_width=dim,
                    max_full_height=1024,
                    max_thumb_width=200,
                    max_thumb_height=200,
                    webp_lossless=True,
                    deterministic_mode=True,  # Включаем детерминизм
                    rembg_seed=42,
                    rembg_num_threads_deterministic=1,
                    rembg_model="u2net",
                )
                processor_det = ImageProcessor(config_deterministic)
                return await processor_det.process_single(content, remove_bg=True)
            case 4:  # WEBP LOSSY
                config_fast = ImageProcessingConfig(
                    max_full_width=dim,
                    max_full_height=dim,
                    max_thumb_width=200,
                    max_thumb_height=200,
                    webp_lossless=False,  # Lossy для скорости и размера
                    webp_quality=quality,
                    deterministic_mode=False,  # Отключаем детерминизм
                    rembg_num_threads_fast=4,
                    rembg_model="u2net",
                )
                processor_fast = ImageProcessor(config_fast)
                return await processor_fast.process_single(content, remove_bg=True)
            case 5:  # WEBP LOSSY BATCH
                config_fast = ImageProcessingConfig(**settings.imageprocessing_config)
                processor_fast = ImageProcessor(config_fast)
                contents = [content] * 10
                result = await processor_fast.process_batch(contents, remove_bg=True)
                # compaire results
                return result[-1]
            case _:  # WEBP LOSSY
                config_fast = ImageProcessingConfig(**settings.imageprocessing_config)
                processor_fast = ImageProcessor(config_fast)
                return await processor_fast.process_single(content, remove_bg=True)

    async def create_img2(
        self,
        content: bytes,
        description: str,
        table: str,
        content_include: int = 0,
        processor_type: int = 4,
    ) -> dict | tuple:
        """
        загрузка изображения в базу данных:
        content: изображегние в байтах
        description: tags
        table: таблица к которой принадлежит рисунок
        processor_type: тип процессора
        1. дедупликация (ищет нет ли уже похожего
        2. преобраование (удаление фона, уменьшение размера
        3. создание thumbnail
        4. загрузка в базу данных
        return {'tags': tags, 'fid': fid, 'fid_thumb': fid_thumb}, content_data
        """
        # 0. get hash
        source_hash = FastImageHasher.xxhash64(content)
        # 1. find by hash
        res: dict = await self.click_repo.get_by_id(
            "data_hash", source_hash, ["fid", "fid_thumb", "tags"]
        )
        if (
            res
        ):  # изображение с этим хэшем уже есть - просто возвращаем его без создания нового
            fid, fid_thumb, tags = res.values()
            content_data: bytes | None = None
            if content_include == 1:
                content_data = await self.seaweed_repo.get_by_fid(fid, self.fs)
            elif content_include == 2:
                content_data = await self.seaweed_repo.get_by_fid(fid_thumb, self.fs)
            return {"tags": tags, "fid": fid, "fid_thumb": fid_thumb}, content_data
        # 2. загруженное изображение новое - обрабатываем
        result = await self.image_processing(content, processor_type)
        if result:
            full_data, thumb_data, meta_data = result
            # 3. save to seaweed
            fid = await self.fs.upload(full_data)
            fid_thumb = await self.fs.upload(thumb_data)
            # 4. save to clickhouse
            # 4.1. meta data generation
            meta = make_meta(
                fid,
                fid_thumb,
                full_data,
                thumb_data,
                description,
                source_hash,
                table,
                meta_data.get("full_mime_type"),
            )
            # logger.warning(f'{meta=}')
            # 4.2. saving
            await self.click_repo.create(meta)
            # возврат результата
            result = {"tags": meta.get("tags"), "fid": fid, "fid_thumb": fid_thumb}
            match content_include:
                case 0:
                    return result, None
                case 1:
                    return result, full_data
                case _:
                    return result, thumb_data
        else:
            raise HTTPException(
                status_code=500, detail="обработка изображения не удалась"
            )

    async def create_img_light(
        self, content: bytes, description: str, table: str, content_include: int = 1
    ) -> Tuple[dict, Union[bytes, None]]:
        """
        загрзука готовых png изображений с прозрачным фоном в базу данных:
        1. дедупликация (ищет нет ли уже похожего
        3. создание thumbnail
        4. загрузка в базу данных
        """
        # 0. get hash
        source_hash = FastImageHasher.xxhash64(content)
        # 1. find by hash
        res: dict = await self.click_repo.get_by_id(
            "data_hash", source_hash, ["fid", "fid_thumb", "tags"]
        )
        if (
            res
        ):  # изображение с этим хэшем уже есть - просто возвращаем его без создания нового
            fid, fid_thumb, tags = res.values()
            content_data: bytes | None = None
            if content_include == 1:
                content_data = await self.seaweed_repo.get_by_fid(fid, self.fs)
            elif content_include == 2:
                content_data = await self.seaweed_repo.get_by_fid(fid_thumb, self.fs)
            return {"tags": tags, "fid": fid, "fid_thumb": fid_thumb}, content_data
        # 2. загруженное изображение новое - обрабатываем
        thumb_data = await create_thumbnail(content)
        if thumb_data:
            # 3. save to seaweed
            fid = await self.fs.upload(content)
            fid_thumb = await self.fs.upload(thumb_data)
            # 4. save to clickhouse
            # 4.1. meta data generation
            meta = make_meta(
                fid,
                fid_thumb,
                content,
                thumb_data,
                description,
                source_hash,
                table,
                get_mime_type(content),
            )
            logger.warning(f"{meta=}")
            # 4.2. saving
            await self.click_repo.create(meta)
        # возврат результата
        match content_include:
            case 0:
                result = {"test": source_hash}, None
            case 1:
                result = {"test": source_hash}, content
            case _:
                result = {"test": source_hash}, thumb_data
        return result

    async def delete_img(self, fid: str, table: str) -> bool:
        """
        удаление изображения
        1. поиск в clickhouse by fid
        2. получение fid_thumb
        3. удаление 2-х записей из seaweed
        4. удаление fid seaweed
        """
        # 1. поиск в clickhouse by fid
        response: dict = await self.click_repo.get_by_id("fid", fid)
        if not response:
            raise HTTPException(
                status_code=404, detail=f"Record with id '{fid}' not Found"
            )
        logger.warning(f"1==={response=}")
        # 2. получение fid_thumb
        fid_thumb = response.get("fid_thumb")
        # 3. удаление 2-х записей из seaweed
        try:
            await self.fs.delete(fid)
        except ClientResponseError as e:
            if e.status != 404:  # если 404 значит нужно продолжать удалдениие в click
                raise e
        try:
            await self.fs.delete(fid_thumb)
        except ClientResponseError as e:
            if e.status != 404:  # если 404 значит нужно продолжать удалдениие в click
                raise e
        # 4. удаление fid seaweed
        await self.click_repo.soft_delete("fid", fid, table)
        return True

    async def get(
        self, page: int = 1, page_size: int = 20, order_by: str = None
    ) -> dict:
        """
        получение списка изображений
        """
        response = await self.click_repo.get(
            order_by=order_by, limit=page_size, page=page, fields=("fid", "fid_thumb")
        )
        fids = [{v.get("fid"): v.get("fid_thumb")} for v in response]
        result = {"page": page, "page_size": page_size, "items": fids}
        return result

    async def get_thumbnail_id(self, fid: str) -> str:
        """
        получение thumbnail: url_thumbnail
        """
        result = await self.click_repo.get_by_id("fid", fid)
        return result.get("fid_thumb")

    async def get_image(self, fid: str) -> bytes:
        """
        получение изображения по fid (любого)
        """
        content: bytes = await self.seaweed_repo.get_by_fid(fid, self.fs)
        return content

    async def get_direct_image(self, fid: str) -> bytes:
        """
        получение изображения по fid (любого)
        """
        image_url = f"{settings.seaweed_url}/{fid}"
        # logger.info(f'{image_url=}')
        async with aiohttp.ClientSession() as client:
            async with client.get(image_url) as response:
                content: bytes = await response.read()
        return content

    async def get_fid_thumb(self, fid: str) -> dict:
        """
        получение fid_thumb by fid
        {
            "fid": "4,08f358d709",
            "fid_thumb": "1,09f5d17a2b"
        }
        """
        result: dict = await self.click_repo.get_by_id("fid", fid, ["fid", "fid_thumb"])
        return result

    async def get_fids_thumb(self, fids: list) -> dict:
        """
        получение список fid_thumb by списко fids
        [{
            "fid": "4,08f358d709",
            "fid_thumb": "1,09f5d17a2b"
        }, ...]
        """
        result: dict = await self.click_repo.get_by_ids(
            "fid", fids, ["fid", "fid_thumb"]
        )
        return result

    async def get_thumb_by_fid(self, fid: str) -> bytes:
        """
        получение thumbnail
        """
        # 1. получение fid_thumb
        result: dict = await self.click_repo.get_by_id("fid", fid, ["fid", "fid_thumb"])
        fid_thumb = result.get("fid_thumb")
        # 2. получение изображения
        result: bytes = await self.get_image(fid_thumb)
        return result

    async def search_fid_by_tag(self, tag_value: str) -> List[dict]:
        """
        поиск по тэгу. возвращает пару {fid: fid_thumbnail}
        ПЕРЕДЕЛАТЬ
        """
        # 1. получение fid: fid_thumb
        result: List[dict] = await self.click_repo.exact_search(tag_value)
        return result

    async def search_image_by_tag(self, tag_value: str, image_type: int) -> bytes:
        """
        поиск изображеня по тегу
        возвращает 1 - полное изображение
                    2 thumbnail
        """
        fids: dict = await self.search_fid_by_tag(tag_value)
        if fids:
            if image_type == 1:
                fid = fids.get("fid")
            else:
                fid = fids.get("fid_thumb")
        result = await self.get_image(fid)
        return result

    async def get_direct_url(self, fid: str):
        """
        получение url изображения
        """
        public_url: str = await self.fs.get_public_url(fid)
        url: str = await self.fs.get_url(fid)
        return {"fid": fid, "url": url, "public_url": public_url}

    async def test_create_img(
        self, content: bytes, dim: int, size: int, type: int, quality: int, fu: bool
    ) -> bytes:
        """
        content: изображение в байтах
        """
        # 1. обработка (удаление фона, уменьшение размера, создание thumbnail, получение метаданных)
        source_hash = FastImageHasher.xxhash64(content)
        logger.warning(f"{source_hash=}")
        match type:
            case 1:  # PNG
                full_data, thumb_data, meta_data = image_aligning(
                    content, True, dim, size, quality
                )
            case 2:  # OLD WEBP
                full_data, thumb_data, meta_data = process_image_to_webp(
                    content=content,
                    remove_bg=True,
                    max_size_kb=size,
                    thumb_size=20,
                    dim=dim,
                    quality=quality,
                )
            case 3:  # WEBP LOSSLESS
                config_deterministic = ImageProcessingConfig(
                    max_full_width=dim,
                    max_full_height=1024,
                    max_thumb_width=200,
                    max_thumb_height=200,
                    webp_lossless=True,
                    deterministic_mode=True,  # Включаем детерминизм
                    rembg_seed=42,
                    rembg_num_threads_deterministic=1,
                    rembg_model="u2net",
                )
                processor_det = ImageProcessor(config_deterministic)
                full_data, thumb_data, meta_data = await processor_det.process_single(
                    content, remove_bg=True
                )
            case 4:  # WEBP LOSSY
                config_fast = ImageProcessingConfig(
                    max_full_width=dim,
                    max_full_height=dim,
                    max_thumb_width=200,
                    max_thumb_height=200,
                    webp_lossless=False,  # Lossy для скорости и размера
                    webp_quality=quality,
                    deterministic_mode=False,  # Отключаем детерминизм
                    rembg_num_threads_fast=4,
                    rembg_model="u2net",
                )
                processor_fast = ImageProcessor(config_fast)
                full_data, thumb_data, meta_data = await processor_fast.process_single(
                    content, remove_bg=True
                )
            case 5:  # WEBP LOSSY BATCH
                config_fast = ImageProcessingConfig(**settings.imageprocessing_config)
                """"
                config_fast = ImageProcessingConfig(
                    max_full_width=dim, max_full_height=dim, max_thumb_width=200, max_thumb_height=200,
                    webp_lossless=False,  # Lossy для скорости и размера
                    webp_quality=quality, deterministic_mode=False,  # Отключаем детерминизм
                    rembg_num_threads_fast=4, rembg_model="u2net"
                )
                """
                processor_fast = ImageProcessor(config_fast)
                contents = [content] * 10
                # full_data, thumb_data, meta_data
                result = await processor_fast.process_batch(contents, remove_bg=True)
                # compaire results
                # xxh = FastImageHasher.xxhash64
                # tmp = [(xxh(fd), xxh(td), len(fd), len(td)) for fd, td, meta in result]
                # jprint(tmp)
                logger.warning("-------------------------")
                full_data, thumb_data, meta_data = result[-1]
            case _:  # WEBP LOSSY
                config_fast = ImageProcessingConfig(**settings.imageprocessing_config)
                processor_fast = ImageProcessor(config_fast)
                full_data, thumb_data, meta_data = await processor_fast.process_single(
                    content, remove_bg=True
                )
        if fu:
            content: bytes = full_data
        else:
            content: bytes = thumb_data
        return content


def get_seaweeds_service(
    fs: SeaweedFSManager = Depends(get_swfs),
    click_repo_factory: ClickHouseRepositoryFactory = Depends(
        get_clickhouse_repository_factory
    ),
) -> SeaweedsService:
    """
    фабрика для вызова SeaweedsService
    """
    return SeaweedsService(fs=fs, click_repo_factory=click_repo_factory)
