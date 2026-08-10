# app.core.utils.image_processor.py
"""
обработка изображегниий с детерминированным результатом (для того что бы по хешам дедуплицировать входные данные
"""
import asyncio
import io
import gc
import threading
import os
import random
from typing import Tuple, List, Dict, Any
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from PIL import Image, ImageOps
import numpy as np
# import onnxruntime as ort
from loguru import logger


# Импортируем rembg на уровне модуля
# from rembg import remove, new_session
from app.core.utils.rembg_import import get_remove, get_new_session


@dataclass
class ImageProcessingConfig:
    """Конфигурация обработки изображений"""

    # Размеры
    max_full_width: int = 1200
    max_full_height: int = 1200
    max_thumb_width: int = 150
    max_thumb_height: int = 150
    max_file_size_bytes: int = 2 * 100 * 1024  # 100 KB

    # WebP настройки
    webp_lossless: bool = True
    webp_quality: int = 100  # Для lossy режима (1-100)
    webp_method: int = 6  # 0-6, 6 = максимальное сжатие
    webp_alpha_quality: int = webp_quality - 5  # Качество альфа-канала (0-100)
    webp_exact: bool = True  # Бит-ту-бит сохранение

    # Настройки прозрачности
    alpha_threshold: int = 20  # Бинаризация альфа-канала (0-255)
    margin_pct: float = 0.05  # Отступ при кропе

    # U²-Net настройки
    rembg_model: str = "u2net"  # u2net, u2net_human_seg, u2net_cloth_seg, isnet-anime
    rembg_seed: int = 42  # Seed для детерминированности (используется только при deterministic_mode=True)

    # Режимы работы
    deterministic_mode: bool = True  # True: детерминированно (медленнее), False: производительно (быстрее)
    rembg_num_threads_deterministic: int = 1  # Потоков в детерминированном режиме
    rembg_num_threads_fast: int = 4  # Потоков в быстром режиме

    # Производительность
    max_workers: int = 4  # Количество потоков для CPU-bound операций
    cleanup_every: int = 5  # Очищать память каждые N изображений

    # Формат сохранения
    save_format: str = "WEBP"  # WEBP, PNG (для отладки)

    def __post_init__(self):
        """Валидация параметров"""
        if self.webp_quality < 1 or self.webp_quality > 100:
            raise ValueError("webp_quality должен быть в диапазоне 1-100")
        if self.webp_alpha_quality < 0 or self.webp_alpha_quality > 100:
            raise ValueError("webp_alpha_quality должен быть в диапазоне 0-100")
        if self.alpha_threshold < 0 or self.alpha_threshold > 255:
            raise ValueError("alpha_threshold должен быть в диапазоне 0-255")
        if self.rembg_num_threads_deterministic < 1:
            raise ValueError("rembg_num_threads_deterministic должен быть >= 1")
        if self.rembg_num_threads_fast < 1:
            raise ValueError("rembg_num_threads_fast должен быть >= 1")

    @property
    def rembg_num_threads(self) -> int:
        """Возвращает количество потоков в зависимости от режима"""
        if self.deterministic_mode:
            return self.rembg_num_threads_deterministic
        else:
            return self.rembg_num_threads_fast


class ImageProcessor:
    """
    Детерминированная/производительная обработка изображений с поддержкой:
    - Удаления фона (U²-Net) с настраиваемым детерминизмом
    - Ресайза с сохранением пропорций
    - Конвертации в WebP (lossless/lossy)
    - Пакетной обработки с очисткой памяти
    """

    def __init__(self, config: ImageProcessingConfig = None):
        self.config = config or ImageProcessingConfig()
        self._rembg_session = None
        self._executor = ThreadPoolExecutor(max_workers=self.config.max_workers)
        self._batch_counter = 0
        self._rembg_lock = asyncio.Lock()  # Меняем на asyncio.Lock
        self._loading_task = None  # Новое поле для фоновой загрузки

        if self.config.deterministic_mode:
            self._setup_deterministic_environment()
        else:
            self._setup_performance_environment()

        # НЕ загружаем синхронно, а запускаем в фоне
        self._loading_task = asyncio.create_task(self._load_rembg_async())

        mode_str = "детерминированный" if self.config.deterministic_mode else "производительный"
        logger.info(
            f"ImageProcessor инициализирован: режим={mode_str}, "
            f"lossless={self.config.webp_lossless}, "
            f"threads={self.config.rembg_num_threads}, "
            f"model={self.config.rembg_model}"
        )

    def _setup_deterministic_environment(self):
        os.environ["OMP_NUM_THREADS"] = str(self.config.rembg_num_threads_deterministic)
        os.environ["PYTHONHASHSEED"] = str(self.config.rembg_seed)

        if self.config.rembg_seed is not None:
            random.seed(self.config.rembg_seed)
            np.random.seed(self.config.rembg_seed)
            logger.debug(f"Детерминированный режим: seed={self.config.rembg_seed}")

    def _setup_performance_environment(self):
        if "OMP_NUM_THREADS" in os.environ:
            del os.environ["OMP_NUM_THREADS"]
        if "PYTHONHASHSEED" in os.environ:
            del os.environ["PYTHONHASHSEED"]
        logger.debug(f"Производительный режим: без ограничений, threads={self.config.rembg_num_threads_fast}")

    async def _load_rembg_async(self):
        """Асинхронная загрузка модели в фоне"""
        try:
            loop = asyncio.get_event_loop()
            new_session = await loop.run_in_executor(
                self._executor,
                lambda: __import__('rembg').get_new_session()
            )
            self._rembg_session = new_session(self.config.rembg_model)
            logger.info("Модель rembg успешно загружена")
        except Exception as e:
            logger.error(f"Ошибка загрузки модели rembg: {e}")
            self._rembg_session = None
            raise

    async def _get_rembg_session(self):
        """
        Ленивая потокобезопасная загрузка модели rembg.
        Модель загружается один раз при первом вызове.
        """
        if self._rembg_session is not None:
            return self._rembg_session

        async with self._rembg_lock:
            if self._rembg_session is not None:
                return self._rembg_session

            if self._loading_task and not self._loading_task.done():
                await self._loading_task
                return self._rembg_session

            # Если по какой-то причине загрузка не запущена
            if self._loading_task is None or self._loading_task.done():
                self._loading_task = asyncio.create_task(self._load_rembg_async())
                await self._loading_task

            return self._rembg_session

    # ==================== ПУБЛИЧНЫЕ МЕТОДЫ (НЕ МЕНЯЕМ) ====================

    async def process_single(
            self, image_bytes: bytes, remove_bg: bool = True
    ) -> Tuple[bytes, bytes, Dict[str, Any]]:
        """
        Обработка одного изображения (асинхронно)
        """
        return await self._process_single_async(image_bytes, remove_bg)

    async def process_batch(
            self, images: List[bytes], remove_bg: bool = True, cleanup_every: int = None
    ) -> List[Tuple[bytes, bytes, Dict[str, Any]]]:
        """
        Пакетная обработка изображений с очисткой памяти
        """
        cleanup_every = cleanup_every or self.config.cleanup_every
        results = []
        total = len(images)

        # Semaphore для контроля параллелизма
        semaphore = asyncio.Semaphore(self.config.max_workers)

        async def process_one(idx, img_bytes):
            async with semaphore:
                try:
                    return idx, await self._process_single_async(img_bytes, remove_bg), None
                except Exception as e:
                    logger.error(f"Ошибка обработки изображения {idx}: {e}", exc_info=True)
                    return idx, (None, None, {"error": str(e), "index": idx}), None

        logger.info(f"Начало пакетной обработки {total} изображений, cleanup_every={cleanup_every}")

        tasks = [process_one(i, img) for i, img in enumerate(images)]

        for i, task in enumerate(asyncio.as_completed(tasks)):
            idx, result, _ = await task
            results.append(result)

            if (i + 1) % cleanup_every == 0:
                await self._cleanup_memory()
                logger.debug(f"Обработано {i + 1}/{total}, выполнена очистка памяти")

            if (i + 1) % (cleanup_every * 10) == 0:
                gc.collect()
                logger.debug(f"Выполнен принудительный GC после {i + 1} изображений")

        await self._cleanup_memory()
        gc.collect()

        success_count = len([r for r in results if r[0] is not None])
        logger.info(f"Пакетная обработка завершена. Успешно: {success_count}/{total}")
        return results

    def process_single_sync(
            self, image_bytes: bytes, remove_bg: bool = True
    ) -> Tuple[bytes, bytes, Dict[str, Any]]:
        """
        Синхронная версия для простых случаев
        """
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(
                self.process_single(image_bytes, remove_bg)
            )
        finally:
            loop.close()

    # ==================== ВНУТРЕННИЕ МЕТОДЫ (НЕ МЕНЯЕМ) ====================

    async def _process_single_async(
            self, image_bytes: bytes, remove_bg: bool
    ) -> Tuple[bytes, bytes, Dict[str, Any]]:
        """
        Основная асинхронная обработка
        """
        logger.info("image processing 1._load_and_prepare START")
        image, metadata = await self._load_and_prepare(image_bytes)
        logger.info("image processing 1._load_and_prepare END")
        
        if remove_bg and self._rembg_session:
            logger.info("image processing 2._remove_background_async START")
            image = await self._remove_background_async(image)
            logger.info("image processing 2._remove_background_async END")
            logger.info("image processing 3._smart_crop START")
            image = self._smart_crop(image)
            logger.info("image processing 3._smart_crop END")

        logger.info("image processing 4._create_full_image START")
        full_data = await self._create_full_image(image)
        logger.info("image processing 4._create_full_image END")

        logger.info("image processing 4._create_thumbnail START")
        thumb_data = await self._create_thumbnail(image)
        logger.info("image processing 4._create_thumbnail END")
        
        logger.info("image processing 5.metadata.update START")
        metadata.update(
            {'full_size_bytes': len(full_data), 'thumb_size_bytes': len(thumb_data),
             'full_mime': f'image/{self.config.save_format.lower()}',
             'thumb_mime': f'image/{self.config.save_format.lower()}', 'has_alpha': image.mode == 'RGBA',
             'mode': 'deterministic' if self.config.deterministic_mode else 'performance',
             'config': {'deterministic_mode': self.config.deterministic_mode,
                        'lossless': self.config.webp_lossless,
                        'quality': self.config.webp_quality if not self.config.webp_lossless else None,
                        'rembg_seed': self.config.rembg_seed if self.config.deterministic_mode else None,
                        'rembg_model': self.config.rembg_model,
                        'rembg_num_threads': self.config.rembg_num_threads}}
        )
        logger.info("image processing 5.metadata.update END")

        return full_data, thumb_data, metadata

    async def _load_and_prepare(self, image_bytes: bytes) -> Tuple[Image.Image, Dict]:
        """Загрузка и подготовка изображения"""
        loop = asyncio.get_event_loop()

        def _load():
            img = Image.open(io.BytesIO(image_bytes))
            img = ImageOps.exif_transpose(img)
            return img

        image = await loop.run_in_executor(self._executor, _load)

        metadata = {'original_format': image.format, 'original_mode': image.mode, 'original_size': image.size}

        return image, metadata

    async def _remove_background_async(self, image: Image.Image) -> Image.Image:
        """Асинхронное удаление фона"""
        loop = asyncio.get_event_loop()

        def _remove_bg():
            # Получаем сессию (ждем если загружается)
            # Используем _get_rembg_session но это async, поэтому в синхронном коде
            # Проверяем напрямую
            if self._rembg_session is None:
                logger.warning("Rembg сессия не доступна, возвращаем исходное изображение")
                return image.convert('RGBA')

            # Конвертируем в RGB для лучших результатов
            if image.mode == 'RGBA':
                rgb_img = Image.new('RGB', image.size, (255, 255, 255))
                rgb_img.paste(image, mask=image.split()[-1])
            else:
                rgb_img = image.convert('RGB')

            from rembg import get_remove
            remove = get_remove()
            result = remove(rgb_img, session=self._rembg_session)
            return result.convert('RGBA')

        return await loop.run_in_executor(self._executor, _remove_bg)

    def _normalize_alpha_channel(self, image: Image.Image) -> Image.Image:
        """Нормализация альфа-канала для детерминированности"""
        if image.mode != 'RGBA':
            return image

        r, g, b, a = image.split()
        binary_alpha = a.point(lambda p: 255 if p > self.config.alpha_threshold else 0)
        return Image.merge('RGBA', (r, g, b, binary_alpha))

    def _smart_crop(self, image: Image.Image) -> Image.Image:
        """Умный кроп с выравниванием до четных размеров"""
        bbox = image.getbbox()
        if not bbox:
            return image

        obj_w = bbox[2] - bbox[0]
        obj_h = bbox[3] - bbox[1]
        margin = int(max(obj_w, obj_h) * self.config.margin_pct)

        left = max(0, bbox[0] - margin)
        top = max(0, bbox[1] - margin)
        right = min(image.width, bbox[2] + margin)
        bottom = min(image.height, bbox[3] + margin)

        if (right - left) % 2:
            right = min(image.width, right + 1)
        if (bottom - top) % 2:
            bottom = min(image.height, bottom + 1)

        cropped = image.crop((left, top, right, bottom))

        if cropped.mode == 'RGBA' and cropped.width > 0 and cropped.height > 0:
            alpha = cropped.split()[-1]
            try:
                if alpha.getpixel((cropped.width // 2, 0)) < 10:
                    cropped = cropped.crop((0, 1, cropped.width, cropped.height))
                if cropped.height > 0 and alpha.getpixel((0, cropped.height // 2)) < 10:
                    cropped = cropped.crop((1, 0, cropped.width, cropped.height))
            except IndexError:
                pass

        return cropped

    async def _create_full_image(self, image: Image.Image) -> bytes:
        """Создание full-изображения с контролем размера"""
        loop = asyncio.get_event_loop()

        def _create():
            temp_img = image.copy()
            temp_img.thumbnail(
                (self.config.max_full_width, self.config.max_full_height), Image.Resampling.LANCZOS
            )
            data = self._save_image(temp_img)

            if len(data) > self.config.max_file_size_bytes:
                scale = 0.9
                while len(data) > self.config.max_file_size_bytes and scale > 0.4:
                    new_size = tuple(int(dim * scale) for dim in temp_img.size)
                    temp_img = temp_img.resize(new_size, Image.Resampling.LANCZOS)
                    data = self._save_image(temp_img)
                    scale -= 0.1

            return data

        return await loop.run_in_executor(self._executor, _create)

    def _save_image(self, image: Image.Image) -> bytes:
        """Сохранение изображения с учетом настроек формата"""
        buf = io.BytesIO()

        if self.config.save_format.upper() == "WEBP":
            save_kwargs = {'format': 'WEBP', 'method': self.config.webp_method,
                           'exact': self.config.webp_exact if self.config.webp_lossless else False}

            if self.config.webp_lossless:
                save_kwargs['lossless'] = True
                save_kwargs['quality'] = 100
                save_kwargs['alpha_quality'] = self.config.webp_alpha_quality
            else:
                save_kwargs['lossless'] = False
                save_kwargs['quality'] = self.config.webp_quality
                save_kwargs['alpha_quality'] = self.config.webp_alpha_quality

            image.save(buf, **save_kwargs)

        elif self.config.save_format.upper() == "PNG":
            image.save(buf, format='PNG', optimize=True, compress_level=9)

        else:
            raise ValueError(f"Unsupported format: {self.config.save_format}")

        return buf.getvalue()

    async def _create_thumbnail(self, image: Image.Image) -> bytes:
        """Thumbnail в JPEG (без прозрачности)"""
        loop = asyncio.get_event_loop()

        def _create():
            if image.mode == 'RGBA':
                bg = Image.new('RGB', image.size, (255, 255, 255))
                bg.paste(image, mask=image.split()[-1])
                img = bg
            else:
                img = image.convert('RGB')

            img.thumbnail(
                (self.config.max_thumb_width, self.config.max_thumb_height), Image.Resampling.LANCZOS
            )

            square = Image.new('RGB', (self.config.max_thumb_width, self.config.max_thumb_height), (255, 255, 255))
            x = (self.config.max_thumb_width - img.width) // 2
            y = (self.config.max_thumb_height - img.height) // 2
            square.paste(img, (x, y))

            buf = io.BytesIO()
            square.save(buf, format='JPEG', quality=85, optimize=True)
            return buf.getvalue()

        return await loop.run_in_executor(self._executor, _create)

    async def _cleanup_memory(self):
        """Очистка памяти для предотвращения артефактов"""
        loop = asyncio.get_event_loop()

        def _clean():
            Image._initialized = False

        await loop.run_in_executor(self._executor, _clean)
        self._batch_counter += 1

    # ==================== МЕТОДЫ ДЛЯ ТЕСТИРОВАНИЯ (НЕ МЕНЯЕМ) ====================

    async def shutdown(self):
        """Корректное завершение работы"""
        # Ждем завершения загрузки модели
        if self._loading_task and not self._loading_task.done():
            await self._loading_task
            
        if self._rembg_session is not None:
            del self._rembg_session
            self._rembg_session = None
        self._executor.shutdown(wait=True)
        logger.info("ImageProcessor завершил работу")

    def get_config_info(self) -> Dict[str, Any]:
        """Получить информацию о текущей конфигурации"""
        return {'deterministic_mode': self.config.deterministic_mode, 'lossless': self.config.webp_lossless,
                'quality': self.config.webp_quality if not self.config.webp_lossless else 'N/A',
                'rembg_model': self.config.rembg_model,
                'rembg_seed': self.config.rembg_seed if self.config.deterministic_mode else None,
                'rembg_num_threads': self.config.rembg_num_threads, 'max_workers': self.config.max_workers,
                'save_format': self.config.save_format, 'max_file_size_bytes': self.config.max_file_size_bytes}

    def is_rembg_available(self) -> bool:
        """Проверка доступности модели rembg"""
        return self._rembg_session is not None

    def switch_mode(self, deterministic: bool):
        """
        Переключение режима работы (требует перезагрузки модели)
        """
        if self.config.deterministic_mode == deterministic:
            logger.info(f"Режим уже установлен: {'детерминированный' if deterministic else 'производительный'}")
            return

        self.config.deterministic_mode = deterministic
        # Перезагружаем сессию с новыми настройками
        # Синхронный метод - оставляем как есть для совместимости
        self._get_rembg_session_sync()
        # Или асинхронный вызов
        # asyncio.create_task(self._reload_model())

        mode_str = "детерминированный" if deterministic else "производительный"
        logger.info(f"Переключен режим: {mode_str}, threads={self.config.rembg_num_threads}")