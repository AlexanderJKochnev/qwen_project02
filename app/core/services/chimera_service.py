# app.core.services.image_service.py
"""
mixin for service layer of models with images
"""

from typing import Any, Dict, Tuple

from fastapi import HTTPException, Request, UploadFile
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.database.seaweed_async import SeaweedFSManager
from app.core.config.project_config import settings
from app.core.repositories.array_repository import ArrayRepository
from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
    ClickHouseRepositoryFactory,
)

# from app.core.config.database.seaweed_async import get_swfs
from app.core.repositories.seaweed_repository import SeaweedRepository
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.types import ModelType
from app.core.utils.hashes import FastImageHasher
from app.core.utils.headers import make_meta
from app.core.utils.image_processor import ImageProcessingConfig, ImageProcessor
from app.core.utils.image_webp import process_image_to_webp
from app.dependencies import get_clickhouse_repository_factory, get_swfs


class ChimeraService:
    """
    микс ArrayService & SeaweedsService:
    выносим все dependencies, что бы можно было запускать вне fastapi
    тестируем методы в SeaweedsService затем переносим сюда
    seaweeds & array endpoints
    0. test image processing
    0. add images for record
    1. get list of id: fids, thumbnail_fids
    2. get image by id
    3. delete image fids from record
    4. prune seaweed/click from free image
    """

    model: ModelType
    repository: ArrayRepository | Repository
    seaweed_repo = SeaweedRepository
    seaweed_fids = settings.IMAGE_FIELD

    @classmethod
    async def hash_exists(
        cls, source_hash: int, ch_repository: ClickHouseRepository
    ) -> tuple | None:
        """
        проверка - существует ли уже изображение если да - возвращает fis fid_thumb, если нет - None
        """
        res: dict = await ch_repository.get_by_id(
            "data_hash", source_hash, ["fid", "fid_thumb", "tags"]
        )
        if (
            res
        ):  # изображение с этим хэшем уже есть - просто возвращаем его без создания нового
            fid, fid_thumb, tags = res.values()
            return fid, fid_thumb
        return None

    @classmethod
    async def _find_source_img_in_click_(
        cls,
        source_hash: int,
        ch_repo: ClickHouseRepository,
        fs_manager: SeaweedFSManager,
        full: bool = True,
    ):
        """
        поиск изображения в базе данных по хэшу
        """
        # 3. поиск такого же изображения в базе (по хэшу), если есть берем его

        # source_hash: int = FastImageHasher.xxhash64(content)
        if resp := await cls.hash_exists(source_hash, ch_repo):
            # находим и скачиваем изображение для отображения
            logger.warning(
                f"hash {source_hash} found. image from database will be used"
            )
            fid, fid_thumb = resp
            fi = fid if full else fid_thumb
            result: bytes = await cls.seaweed_repo.get_by_fid(fi, fs_manager)
            return fid, fid_thumb, result
        return None, None, None

    @staticmethod
    async def image_processing(
        content: bytes, type: int = 4
    ) -> Tuple[bytes, bytes, Dict[str, Any]]:
        """обработка изображения разными способами
        по умолчанию - web lossy, все настройки из .env
        return: Tuple(image: bytes, thumb: bytes, metadata: dict
        {original_format,
         original_mode,
         original_size,
         full_size_bytes,
         thumb_size_bytes,
         full_mime,
         thumb_mime,
         has_alpha: RGBA,
         mode: deterministic | performance
         config: {параметры обработки картинки}})
        """

        dim, size, quality, thumb_size = (
            settings.MAX_FULL_HEIGHT,
            settings.MAX_FILE_SIZE,
            settings.WEBP_QUALITY,
            settings.MAX_THUMB_WIDTH,
        )
        imageprocessing_config = settings.imageprocessing_config
        if type < 4:
            imageprocessing_config["webp_lossless"] = False
        match type:
            case 2:  # OLD WEBP
                return process_image_to_webp(
                    content=content,
                    remove_bg=True,
                    max_size_kb=size,
                    thumb_size=thumb_size,
                    dim=dim,
                    quality=quality,
                )
            case 3:  # WEBP LOSSLESS
                config_deterministic = ImageProcessingConfig(**imageprocessing_config)
                processor_det = ImageProcessor(config_deterministic)
                return await processor_det.process_single(content, remove_bg=True)
            case 4:  # WEBP LOSSY
                config_fast = ImageProcessingConfig(**imageprocessing_config)
                processor_fast = ImageProcessor(config_fast)
                return await processor_fast.process_single(content, remove_bg=True)
            case 5:  # WEBP LOSSY BATCH - это массовая обработка изображений
                # здесь просто для примера: на вход нужно подать список изображений
                config_fast = ImageProcessingConfig(**imageprocessing_config)
                processor_fast = ImageProcessor(config_fast)
                contents = [content] * 10
                result = await processor_fast.process_batch(contents, remove_bg=True)
                # compaire results
                return result[-1]
            case _:  # WEBP LOSSY
                config_fast = ImageProcessingConfig(**imageprocessing_config)
                processor_fast = ImageProcessor(config_fast)
                return await processor_fast.process_single(content, remove_bg=True)

    @classmethod
    async def __image_save__(
        cls,
        content: bytes,
        tag: str,
        source_hash: int,
        table: str,
        fs: SeaweedFSManager,
        click_repo: ClickHouseRepository,
        type: int = 4,
        full: bool = False,
        save: bool = True,
    ) -> Tuple[str, str, bytes]:
        """
        * 4. погонка размера удаление фона, создание thumb
        * 5. сохранение в seaweed
        * 6. получение fid/thumb_fid
        * 7. сохранение fid/thumb_fid/tag в каталоге ch
        return fid, thumb_fid, content (subject of full)
        """
        try:
            result: Tuple[bytes, bytes, Dict[str, Any]] = await cls.image_processing(
                content, type
            )
            logger.warning("image processing finished")
            if result:
                full_data, thumb_data, meta_data = result
                if not save:
                    fid = "00,010d0fd3test"
                    fid_thumb = "00,010d0fd3test"
                    return (fid, fid_thumb, full_data if full else thumb_data)

                # * 5. сохранение в seaweed /* 6. получение fid/thumb_fid
                fid = await fs.upload(full_data)
                fid_thumb = await fs.upload(thumb_data)
                # * 7. сохранение fid/thumb_fid/tag в каталоге ch
                meta = make_meta(
                    fid,
                    fid_thumb,
                    full_data,
                    thumb_data,
                    tag,
                    source_hash,
                    table,
                    meta_data.get("full_mime_type"),
                )
                await click_repo.create(meta)
                # возврат результата
                return (fid, fid_thumb, full_data if full else thumb_data)
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Ошибка сохранения изображения в базу данных: {e}",
            )

    @classmethod
    async def append_image_by_id(
        cls,
        id: int,
        file: UploadFile,
        full: bool,
        repo_factory: ClickHouseRepositoryFactory,
        fs_manager: SeaweedFSManager,
        session: AsyncSession,
        extend: bool = False,
    ) -> dict:
        """
        extend: bool = True: добавление в конец массива
                       False: вставка на первое место, остальное сдвигается
        * 1. получение изображения
        * 2. получение id записи + __repr__ для тэга картинки
        * 3. поиск такого же изображения в базе (по хэшу), если есть берем его
        * 4. погонка размера удаление фона, создание thumb
        * 5. сохранение в seaweed
        * 6. получение fid/thumb_fid
        * 7. сохранение fid/thumb_fid/tag в каталоге ch
        8. сохранение fid/thumb_fid в поде seaweed_fids записи.НА ПЕРВОМ МЕСТЕ - ОСТАЛЬНЫЕ СДВИГАЮТСЯ
        9. возврат результата (full_image/thumb)
        """
        # 2. получение id записи + __repr__ для тэга картинки
        tag = await cls.repository.get_repr_by_id(id, session)
        # 1. получение изображения
        content: bytes = await file.read()
        # 3. поиск такого же изображения в базе (по хэшу), если есть берем его
        ch_repo = repo_factory.for_table("images_metadata")
        source_hash: int = FastImageHasher.xxhash64(content)
        if resp := await cls.hash_exists(source_hash, ch_repo):
            # находим и скачиваем изображение для отображения
            logger.warning(
                f"hash {source_hash} found. image from database will be used"
            )
            fid, fid_thumb = resp
            fi = fid if full else fid_thumb
            result: bytes = await cls.seaweed_repo.get_by_fid(fi, fs_manager)
        else:
            # 4-7 return fid, fid_thumb, content
            response = await cls.__image_save__(
                content,
                tag,
                source_hash,
                cls.model.__name__,
                fs_manager,
                ch_repo,
                4,
                full,
            )
            if response:
                fid, fid_thumb, content = response
            else:
                raise HTTPException(
                    status_code=500,
                    detail=f"image for record {id}. {tag} has not been converted",
                )
        # 8. сохранение fid/thumb_fid в поле seaweed_fids записи. записываем в начало
        if extend:
            mtd = cls.repository.add_to_array
        else:
            mtd = cls.repository.add_first_to_array
        resp = await mtd(id, [fid, fid_thumb], cls.seaweed_fids, session)
        result = content
        return {"fid": resp[0], "fid_thumbnail": resp[1], "content": result}

    @classmethod
    async def delete_default_image_by_id(
        cls,
        id: int,
        session: AsyncSession,
    ) -> list | None:
        """
        удаление первого (дефолтного изображения. остальные, если они есть сдвигаются вперед
        return: list =  model.seawwed_fids
        """
        result: list = await cls.repository.del_by_index_array(
            id, 0, cls.seaweed_fids, session, 2
        )
        if isinstance(result, list) and len(result) > 1:
            return result[0:2]
        else:
            return None

    @classmethod
    async def add_image_to_seawee(
        cls,
        file: UploadFile,
        tag: str,
        fs_manager: SeaweedFSManager,
        ch_repo: ClickHouseRepository,
        processor_type: int,
        full: bool,
    ) -> Tuple[str, str]:
        """
        used in starlette-admin ModelView._populate_obj
        add image to seaweed & clickhouse,
        return: tuple(fid, thumbnail_fid)
        """
        content = await file.read()
        # logger.warning(f'{type(content)=}')
        source_hash: int = FastImageHasher.xxhash64(content)
        if resp := await cls.hash_exists(source_hash, ch_repo):
            # находим и и забираем из бд изображение для отображения
            logger.warning(
                f"hash {source_hash} found. image from database will be used"
            )
            fid, fid_thumb = resp
            fi = fid if full else fid_thumb
            content = await cls.seaweed_repo.get_by_fid(fi, fs_manager)
            result = fid, fid_thumb, content
        else:
            result = await cls.__image_save__(
                content,
                tag,
                source_hash,
                cls.model.__name__,
                fs_manager,
                ch_repo,
                processor_type,
                full,
            )
        if result and len(result) == 3:
            return result[0:2]
        else:
            raise HTTPException(
                status_code=505, detail="ошибка преобраования и сохранения изображения"
            )

    @classmethod
    async def save_image_to_sea(
        cls,
        file: UploadFile,
        tag: str,
        id: int | None,
        repo_factory: ClickHouseRepositoryFactory,
        fs_manager: SeaweedFSManager,
        session: AsyncSession,
        save: bool = True,
        approved: bool = False,
    ) -> dict:
        """
        extend: bool = True: добавление в конец массива
                       False: вставка на первое место, остальное сдвигается
        * 1. получение изображения
        ## * 2. получение id записи + __repr__ для тэга картинки
        * 3. поиск такого же изображения в базе (по хэшу), если есть берем его
        * 4. погонка размера удаление фона, создание thumb
        * 5. сохранение в seaweed
        * 6. получение fid/thumb_fid
        * 7. сохранение fid/thumb_fid/tag в каталоге ch
        ## 8. сохранение fid/thumb_fid в поде seaweed_fids записи.НА ПЕРВОМ МЕСТЕ - ОСТАЛЬНЫЕ СДВИГАЮТСЯ
        9. возврат результата (full_image/thumb)
        """
        # 1. получение изображения
        ch_repo = repo_factory.for_table("images_metadata")
        content: bytes = await file.read()
        source_hash: int = FastImageHasher.xxhash64(content)
        # 3. поиск такого же изображения в базе (по хэшу), если есть берем его
        fid, fid_thumb, content2 = await cls._find_source_img_in_click_(
            source_hash, ch_repo, fs_manager
        )
        if fid is None:  # изображения в базе данных нет
            fid, fid_thumb, content2 = await cls.__image_save__(
                content,
                tag,
                source_hash,
                cls.model.__name__,
                fs_manager,
                ch_repo,
                4,
                True,
                save,
            )
        result = content
        return {"fid": fid, "fid_thumbnail": fid_thumb, "content": content2}


class ChimeraHelper:
    """
    методы для получения clickhouse repository factory, SeaweedFSManager
    """

    @staticmethod
    def click_repo(
        request: Request, table_name: str = "images_metadata"
    ) -> ClickHouseRepository:
        """
        получение репозитория clickhouse с сессией
        по умочанию для каталога изображений, а так можно любую таблицу
        """
        # получаем фабрику
        click_repo_factory: ClickHouseRepositoryFactory = (
            get_clickhouse_repository_factory(request)
        )
        # получаем репозиторий для заданной таблицы
        return click_repo_factory.for_table("images_metadata")

    @staticmethod
    def get_fs(request: Request) -> SeaweedFSManager:
        """
        получение клиента seaweed
        """
        return get_swfs(request)
