# app.core.services.image_service.py
"""
mixin for service layer of models with images
"""

from typing import Any, Dict, List, Tuple

from fastapi import HTTPException, Request, UploadFile
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.database.db_async import db_manager
from app.core.config.database.redis_async import RedisManager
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
    async def hash_exists(
        cls, source_hash: int, ch_repository: ClickHouseRepository
    ) -> tuple | None:
        """
        проверка - существует ли уже изображение если да - возвращает fis fid_thumb, если нет - None
        """
        res: dict = await ch_repository.get_ch_by_id(
            "data_hash", source_hash, ["fid", "fid_thumb", "tags"]
        )
        if (
            res
        ):  # изображение с этим хэшем уже есть - просто возвращаем его без создания нового
            fid, fid_thumb, tags = res.values()
            return fid, fid_thumb
        return None

    @staticmethod
    def hash_key(image_hash: int | str) -> str:
        """
        генрирует уникальный ключ для redis
        """
        return f"temp_img:{image_hash}"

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
    async def append_image_by_id(
        cls,
        id: int | None,  #
        file: UploadFile,
        repo_factory: ClickHouseRepositoryFactory,
        fs_manager: SeaweedFSManager,
        session: AsyncSession,
        extend: bool = False,  # True дописать в конец, False в начало
        save: bool = True,  # Сохранять / нет ПРИЗНАК МОБИЛЬНОГО ПРИЛОЖЕНИЯ
        approved: bool = True,  # False - поле approved in ср = True (на будущее проверять добавленные фото
        tag: str = None,  # ручной ввод tag
    ) -> dict:
        """
        запись изображения в базу и в карточку
        """
        # 2. получение tag по id записи + __repr__ для тэга картинки
        logger.critical(f"======================={id}=====================")
        logger.critical(f"{tag=}")
        if id:
            tag = await cls.repository.get_repr_by_id(id, session) or tag

        # 1. обработка изображения result = {fid: str, fid_thumb: str, content: bytes, image_hash: int}
        result: dict = await cls._save_image_to_sea_(
            file, tag, repo_factory, fs_manager, save, approved, id
        )
        # 8. сохранение fid/thumb_fid в поле seaweed_fids записи
        if save:  # только для web, not mobile
            fid, fid_thumb = tuple(result.values())[:2]
            response = await cls._assign_image_to_data_(
                id, session, extend, fid, fid_thumb
            )

        return result

    @classmethod
    async def _save_image_to_sea_(
        cls,
        file: UploadFile,
        tag: str,
        repo_factory: ClickHouseRepositoryFactory,
        fs_manager: SeaweedFSManager,
        save: bool = True,
        approved: bool = False,
        id: int = None,
    ) -> dict:
        """
        * 1. получение изображения
        ## * 2. получение id записи + __repr__ для тэга картинки
        * 3. поиск такого же изображения в базе (по хэшу), если есть берем его
        если нет, то:
        * 4. погонка размера удаление фона, создание thumb
        * 5. сохранение в seaweed
        * 6. получение fid/thumb_fid
        * 7. сохранение fid/thumb_fid/tag в каталоге ch
        9. возврат результата (full_image/thumb)
        """

        ch_repo = repo_factory.for_table("images_metadata")
        # 1. чтение изображения
        content: bytes = await file.read()
        # 2. получение hash
        source_hash: int = FastImageHasher.xxhash64(content)
        # 3. поиск такого же изображения в базе (по хэшу), если есть берем его, ТОЛЬКО ЕСЛИ save = True
        # если save == False значит источник фото и у него не может быьт клона в базе - фото уникальны
        if save:
            fid, fid_thumb, content2 = await cls._find_source_img_in_click_(
                source_hash, ch_repo, fs_manager, save
            )
        if save == False or fid is None:  # это фото или изображения в базе данных нет
            # 4-7 обработка и сохранение изображения
            fid, fid_thumb, content2 = await cls._image_save_(
                content,
                tag,
                source_hash,
                cls.model.__name__,
                fs_manager,
                ch_repo,
                4,
                save,
                id,
                approved,
            )

        return {
            "fid": fid,
            "fid_thumbnail": fid_thumb,
            "content": content2,
            "image_hash": source_hash,
        }

    @classmethod
    async def _find_source_img_in_click_(
        cls,
        source_hash: int,
        ch_repo: ClickHouseRepository,
        fs_manager: SeaweedFSManager,
        save: bool = True,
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
            # fi = fid if full else fid_thumb
            content: bytes = await cls.seaweed_repo.get_by_fid(fid, fs_manager)
            return fid, fid_thumb, content
        return None, None, None

    @classmethod
    async def _image_save_(
        cls,
        content: bytes,
        tag: str,
        source_hash: int,
        table: str,
        fs: SeaweedFSManager,
        click_repo: ClickHouseRepository,
        type: int = 4,
        save: bool = True,
        id: int = None,
        approved: bool = False,
    ) -> Tuple[str, str, bytes]:
        """
        * 4. погонка размера удаление фона, создание thumb
        * 5. сохранение в seaweed
        * 6. получение fid/thumb_fid
        * 7. сохранение fid/thumb_fid/tag в каталоге ch
        return fid, thumb_fid, content (subject of full)
        """
        try:
            # обработка изображения
            result: Tuple[bytes, bytes, Dict[str, Any]] = await cls.image_processing(
                content, type
            )
            logger.warning("image processing finished")
            if result:
                full_data, thumb_data, meta_data = result
                logger.critical(f"{meta_data=}")
                if not save:  # не сохранять ТОЛЬКО ДЛЯ МОБИЛЬНЫХ ПРИЛОЖЕНИЙ
                    fid = "00,010d0fd3test"
                    fid_thumb = "00,010d0fd3test"
                    # сохранить во временной базе данных
                    await cls._redis_save_(
                        source_hash,
                        id=id,
                        tag=tag,
                        full_data=full_data,
                        thumb_data=thumb_data,
                        meta_data=meta_data,
                    )
                    return (fid, fid_thumb, full_data)  # if full else thumb_data)

                # * 5. сохранение в seaweed /* 6. получение fid/thumb_fid
                return await cls._upload_to_seaweed_(
                    full_data,
                    thumb_data,
                    tag,
                    source_hash,
                    table,
                    meta_data,
                    fs,
                    click_repo,
                    approved,
                )
            raise HTTPException(
                status_code=500,
                detail="Ошибка обработки изображения (очистка и подгонка размера)",
            )
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Ошибка сохранения изображения в базу данных: {e}",
            )

    @classmethod
    async def _upload_to_seaweed_(
        cls,
        full_data: bytes,
        thumb_data: bytes,
        tag: str,
        source_hash: int,
        table: str,
        meta_data: dict,
        fs: SeaweedFSManager,
        click_repo: ClickHouseRepository,
        approved: bool = False,  # false для всех c мобильного
    ) -> Tuple[str, str, bytes]:
        """
        непосредственно сохранение в seaweed и и запись в каталоге click
        """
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
            approved,
        )
        await click_repo.create(meta)
        # возврат результата
        return (fid, fid_thumb, full_data)  # if full else thumb_data)

    @classmethod
    async def _redis_save_(
        cls,
        image_hash: int,
        ttl: int = 300,
        **kwargs,
        # id: int | None,
        # tag: str,
        # full_bytes: bytes,
        # thumb_bytes: bytes,
        # meta_data: dict,
        # ttl: int = 300,
    ):
        """
        временное сохранение в redis
        """
        key = cls.hash_key(image_hash)
        logger.pretty(kwargs.get("id"))
        await RedisManager().save_temp_dict(key=key, data=kwargs, ttl=ttl)

    @classmethod
    async def _redis_get_(
        cls,
        image_hash: str | int,
    ) -> tuple[int, str, bytes, bytes, dict]:
        """
        получение данных из redis
        """
        key = cls.hash_key(image_hash)
        data = await RedisManager().get_temp_dict(key)
        if not data:
            raise HTTPException(status_code=404, detail="Not found or expired")
        id: int = data.get("id")
        tag: str = data.get("tag")
        full_data: bytes = data.get("full_data")
        thumb_data: bytes = data.get("thumb_data")
        meta_data: dict = data.get("meta_data")
        logger.warning(f"======={id=}, {tag=}")
        return id, tag, full_data, thumb_data, meta_data

    @classmethod
    async def _assign_image_to_data_(
        cls,
        id: int,
        session: AsyncSession,
        extend: bool = False,  # True - add to the end, False - add to the first place
        *fids,  # fids, fids_thumb, ...
    ) -> List[str]:
        """
        сохраняет fid, fid_thumb в запись
        возвращает все fids для этой записи
        """
        arrayName: str = settings.IMAGE_FIELD
        new_elements: tuple[str, str] = fids

        fids: Tuple = fids
        # 8. сохранение fid/thumb_fid в поле seaweed_fids записи
        if extend:
            mtd = cls.repository.add_to_array  # записываем в конец
        else:
            mtd = cls.repository.add_first_to_array  # записываем в начало
        resp: List = await mtd(id, new_elements, arrayName, session)
        return resp

    @classmethod
    async def save_image_to_sea_starlette(
        cls,
        file: UploadFile,
        tag: str,
        repo_factory: ClickHouseRepositoryFactory,
        fs_manager: SeaweedFSManager,
        save: bool = True,
        approved: bool = False,
    ) -> Tuple[str, str]:
        """
        сохранение
        """
        result: dict = await cls._save_image_to_sea_(
            file, tag, repo_factory, fs_manager, save, approved
        )
        return tuple(result.values())[:2]
        if result is not None:
            async with db_manager.session_maker() as session:
                return await cls._assign_image_to_data_(
                    id, session, True, *tuple(result.values())[:2]
                )  # данные обрабатываются но не сохраняются в
            # return tuple(result.values())[:2]
        return None

    @classmethod
    async def save_approved_image_to_sea(
        cls,
        image_hash: str,
        repo_factory: ClickHouseRepositoryFactory,
        fs: SeaweedFSManager,
        type: int = 4,
    ):
        """
        второй этап мобильного pipeline (первый append_image_by_id с save=False)
        сохранение одобреного изображения в seaweed и items
        1. получение данных из redis
        2. сохранение в seaweed
        3. сохранение в каталог ch
        4. проверка id is not None:
        4.1. сохранение fid/fids_thumb в Item
        """
        if image_hash is None:
            logger.error("empty_request")
            return HTTPException(status_code=404, detail="empty request")
        # 1.
        image_hash: int = int(image_hash)
        data: tuple = await cls._redis_get_(image_hash)
        if data is None:
            raise HTTPException(
                status_code=404,
                detail="There is not temporary saved reecords with that credential",
            )
        ch_repo = repo_factory.for_table("images_metadata")
        table: str = cls.model.__name__
        id, tag, full_data, thumb_data, meta_data = data
        # тестирование
        # return {"result": True, "detail": "Изображение успешно сохранено TEST"}
        # return full_data

        data: Tuple[str, str, bytes] = await cls._upload_to_seaweed_(
            full_data, thumb_data, tag, image_hash, table, meta_data, fs, ch_repo
        )
        if data is not None:
            async with db_manager.session_maker() as session:
                response = await cls._assign_image_to_data_(
                    id, session, False, *data[:2]
                )
            if response is not None:
                return {"result": True, "detail": "Изображение успешно сохранено"}
        return {"result": False, "detail": "Ошибка сохранения изображения"}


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
