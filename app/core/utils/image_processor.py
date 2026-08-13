# app/core/utils/image_processor.py
"""
обработка изображегниий с детерминированным результатом (для того что бы по хешам дедуплицировать входные данные
"""
import asyncio
import io
import gc
import os
import random
from typing import Tuple, List, Dict, Any, Optional
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from PIL import Image, ImageOps
import numpy as np
from loguru import logger

from app.core.utils.rembg_import import get_remove, get_new_session


class RembgLoadError(Exception):
    """Исключение при загрузке модели rembg"""
    pass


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
    webp_quality: int = 100
    webp_method: int = 6
    webp_alpha_quality: int = webp_quality - 5
    webp_exact: bool = True
    
    # Настройки прозрачности
    alpha_threshold: int = 20
    margin_pct: float = 0.05
    
    # U²-Net настройки
    rembg_model: str = "u2net"
    rembg_seed: int = 42
    
    # Режимы работы
    deterministic_mode: bool = True
    rembg_num_threads_deterministic: int = 1
    rembg_num_threads_fast: int = 4
    
    # Производительность
    max_workers: int = 4
    cleanup_every: int = 5
    
    # Формат сохранения
    save_format: str = "WEBP"
    
    def __post_init__(self):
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
    - АСИНХРОННАЯ загрузка модели (не блокирует FastAPI)
    """
    
    def __init__(self, config: ImageProcessingConfig = None):
        self.config = config or ImageProcessingConfig()
        self._rembg_session = None
        self._executor = ThreadPoolExecutor(max_workers = self.config.max_workers)
        self._batch_counter = 0
        self._rembg_lock = asyncio.Lock()
        self._loading_task: Optional[asyncio.Task] = None
        self._is_loaded = False
        self._load_error: Optional[Exception] = None
        
        # Устанавливаем детерминированные настройки (если включено)
        if self.config.deterministic_mode:
            self._setup_deterministic_environment()
        else:
            self._setup_performance_environment()
        
        # НЕ загружаем модель синхронно в __init__
        mode_str = "детерминированный" if self.config.deterministic_mode else "производительный"
        logger.info(
                f"ImageProcessor инициализирован: режим={mode_str}, "
                f"lossless={self.config.webp_lossless}, "
                f"threads={self.config.rembg_num_threads}, "
                f"model={self.config.rembg_model}"
                )
        logger.info("Загрузка модели rembg будет выполнена асинхронно при первом запросе")
    
    def _setup_deterministic_environment(self):
        """Установка детерминированного окружения"""
        os.environ["OMP_NUM_THREADS"] = str(self.config.rembg_num_threads_deterministic)
        os.environ["PYTHONHASHSEED"] = str(self.config.rembg_seed)
        
        if self.config.rembg_seed is not None:
            random.seed(self.config.rembg_seed)
            np.random.seed(self.config.rembg_seed)
            logger.debug(f"Детерминированный режим: seed={self.config.rembg_seed}")
    
    def _setup_performance_environment(self):
        """Установка производительного окружения"""
        if "OMP_NUM_THREADS" in os.environ:
            del os.environ["OMP_NUM_THREADS"]
        if "PYTHONHASHSEED" in os.environ:
            del os.environ["PYTHONHASHSEED"]
        
        logger.debug(f"Производительный режим: без ограничений, threads={self.config.rembg_num_threads_fast}")
    
    async def _load_rembg_model_async(self) -> None:
        """
        Асинхронная загрузка модели rembg в фоновом потоке.
        Вызывается только один раз при первом обращении.
        В случае ошибки выбрасывает RembgLoadError.
        """
        async with self._rembg_lock:
            # Проверяем, не загружена ли уже модель
            if self._is_loaded and self._rembg_session is not None:
                return
            
            # Проверяем, нет ли ошибки от предыдущей попытки
            if self._load_error is not None:
                error = self._load_error
                self._load_error = None
                raise RembgLoadError(f"Ошибка загрузки модели rembg: {error}") from error
            
            # Проверяем, не загружается ли уже модель в фоне
            if self._loading_task is not None and not self._loading_task.done():
                try:
                    await self._loading_task
                    return
                except Exception as e:
                    self._load_error = e
                    raise RembgLoadError(f"Ошибка загрузки модели rembg: {e}") from e
            
            # Запускаем загрузку в фоне
            try:
                loop = asyncio.get_event_loop()
                
                # Функция для загрузки в отдельном потоке
                def _load_model():
                    try:
                        new_session = get_new_session()
                        session = new_session(self.config.rembg_model)
                        logger.info(f"Модель rembg '{self.config.rembg_model}' успешно загружена")
                        return session
                    except Exception as e:
                        logger.error(f"Ошибка загрузки модели rembg: {e}")
                        raise
                
                # ПРАВИЛЬНЫЙ СПОСОБ: напрямую используем run_in_executor
                # run_in_executor возвращает Future, но await корректно его обрабатывает
                session = await loop.run_in_executor(
                        self._executor, _load_model
                        )
                
                self._rembg_session = session
                self._is_loaded = True
                self._load_error = None
                self._loading_task = None
            
            except Exception as e:
                self._load_error = e
                self._is_loaded = False
                self._loading_task = None
                logger.error(f"Ошибка загрузки модели rembg: {e}")
                raise RembgLoadError(f"Не удалось загрузить модель rembg: {e}") from e
    
    async def _ensure_rembg_loaded(self) -> None:
        """
        Убеждаемся, что модель загружена.
        Если модель не загружена - выбрасывает RembgLoadError.
        """
        await self._load_rembg_model_async()
        if self._rembg_session is None:
            raise RembgLoadError("Модель rembg не загружена")
    
    def _get_rembg_session_sync(self) -> Optional[object]:
        """
        Синхронное получение сессии (для обратной совместимости).
        ВНИМАНИЕ: Этот метод блокирующий! Используйте только если уверены,
        что модель уже загружена.
        """
        if self._rembg_session is None:
            raise RembgLoadError("Rembg сессия не загружена. Используйте асинхронный метод.")
        return self._rembg_session
    
    # ==================== ПУБЛИЧНЫЕ МЕТОДЫ ====================
    
    async def process_single(
            self, image_bytes: bytes, remove_bg: bool = True
            ) -> Tuple[bytes, bytes, Dict[str, Any]]:
        """
        Обработка одного изображения (асинхронно)

        Raises:
            RembgLoadError: Если модель не загружена и remove_bg=True
        """
        return await self._process_single_async(image_bytes, remove_bg)
    
    async def process_batch(
            self, images: List[bytes], remove_bg: bool = True, cleanup_every: int = None
            ) -> List[Tuple[bytes, bytes, Dict[str, Any]]]:
        """
        Пакетная обработка изображений с очисткой памяти

        Raises:
            RembgLoadError: Если модель не загружена и remove_bg=True
        """
        cleanup_every = cleanup_every or self.config.cleanup_every
        results = []
        total = len(images)
        
        logger.info(f"Начало пакетной обработки {total} изображений, cleanup_every={cleanup_every}")
        
        for idx, img_bytes in enumerate(images):
            try:
                result = await self._process_single_async(img_bytes, remove_bg)
                results.append(result)
                
                if (idx + 1) % cleanup_every == 0:
                    await self._cleanup_memory()
                    logger.debug(f"Обработано {idx + 1}/{total}, выполнена очистка памяти")
                
                if (idx + 1) % (cleanup_every * 10) == 0:
                    gc.collect()
                    logger.debug(f"Выполнен принудительный GC после {idx + 1} изображений")
            
            except Exception as e:
                logger.error(f"Ошибка обработки изображения {idx}: {e}", exc_info = True)
                results.append((None, None, {"error": str(e), "index": idx}))
        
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
    
    # ==================== ВНУТРЕННИЕ МЕТОДЫ ====================
    
    async def _process_single_async(
            self, image_bytes: bytes, remove_bg: bool
            ) -> Tuple[bytes, bytes, Dict[str, Any]]:
        """
        Основная асинхронная обработка

        Raises:
            RembgLoadError: Если модель не загружена и remove_bg=True
        """
        logger.info("image processing 1._load_and_prepare START")
        image, metadata = await self._load_and_prepare(image_bytes)
        logger.info("image processing 1._load_and_prepare END")
        
        # 2. Удаление фона (опционально)
        if remove_bg:
            # Асинхронно загружаем модель - если не загрузится, выбросит исключение
            logger.info("image processing - waiting for rembg model load START")
            await self._ensure_rembg_loaded()
            logger.info("image processing - waiting for rembg model load END")
            
            logger.info("image processing 2._remove_background_async START")
            image = await self._remove_background_async(image)
            logger.info("image processing 2._remove_background_async END")
            
            logger.info("image processing 3._smart_crop START")
            image = self._smart_crop(image)
            logger.info("image processing 3._smart_crop END")
        
        # 3. Создание full-изображения
        logger.info("image processing 4._create_full_image START")
        full_data = await self._create_full_image(image)
        logger.info("image processing 4._create_full_image END")
        
        # 4. Создание thumbnail
        logger.info("image processing 4._create_thumbnail START")
        thumb_data = await self._create_thumbnail(image)
        logger.info("image processing 4._create_thumbnail END")
        
        # 5. Метаданные
        logger.info("image processing 5.metadata.update START")
        metadata.update(
                {'full_size_bytes': len(full_data), 'thumb_size_bytes': len(thumb_data),
                 'full_mime': f'image/{self.config.save_format.lower()}',
                 'thumb_mime': f'image/{self.config.save_format.lower()}', 'has_alpha': image.mode == 'RGBA',
                 'mode': 'deterministic' if self.config.deterministic_mode else 'performance',
                 'config': {'deterministic_mode': self.config.deterministic_mode, 'lossless': self.config.webp_lossless,
                            'quality': self.config.webp_quality if not self.config.webp_lossless else None,
                            'rembg_seed': self.config.rembg_seed if self.config.deterministic_mode else None,
                            'rembg_model': self.config.rembg_model, 'rembg_num_threads': self.config.rembg_num_threads}}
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
            session = self._rembg_session
            if session is None:
                raise RembgLoadError("Rembg сессия не доступна")
            
            # Конвертируем в RGB для лучших результатов
            if image.mode == 'RGBA':
                rgb_img = Image.new('RGB', image.size, (255, 255, 255))
                rgb_img.paste(image, mask = image.split()[-1])
            else:
                rgb_img = image.convert('RGB')
            
            remove = get_remove()
            result = remove(rgb_img, session = session)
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
            image.save(buf, format = 'PNG', optimize = True, compress_level = 9)
        
        else:
            raise ValueError(f"Unsupported format: {self.config.save_format}")
        
        return buf.getvalue()
    
    async def _create_thumbnail(self, image: Image.Image) -> bytes:
        """Thumbnail в JPEG (без прозрачности)"""
        loop = asyncio.get_event_loop()
        
        def _create():
            if image.mode == 'RGBA':
                bg = Image.new('RGB', image.size, (255, 255, 255))
                bg.paste(image, mask = image.split()[-1])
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
            square.save(buf, format = 'JPEG', quality = 85, optimize = True)
            return buf.getvalue()
        
        return await loop.run_in_executor(self._executor, _create)
    
    async def _cleanup_memory(self):
        """Очистка памяти для предотвращения артефактов"""
        loop = asyncio.get_event_loop()
        
        def _clean():
            Image._initialized = False
        
        await loop.run_in_executor(self._executor, _clean)
        self._batch_counter += 1
    
    # ==================== МЕТОДЫ ДЛЯ ТЕСТИРОВАНИЯ ====================
    
    async def shutdown(self):
        """Корректное завершение работы"""
        # Ждем завершения загрузки модели (если она ещё загружается)
        if self._loading_task and not self._loading_task.done():
            try:
                await self._loading_task
            except Exception as e:
                logger.warning(f"Ошибка при завершении загрузки модели: {e}")
        
        if self._rembg_session is not None:
            del self._rembg_session
            self._rembg_session = None
        
        self._executor.shutdown(wait = True)
        logger.info("ImageProcessor завершил работу")
    
    def get_config_info(self) -> Dict[str, Any]:
        """Получить информацию о текущей конфигурации"""
        return {'deterministic_mode': self.config.deterministic_mode, 'lossless': self.config.webp_lossless,
                'quality': self.config.webp_quality if not self.config.webp_lossless else 'N/A',
                'rembg_model': self.config.rembg_model,
                'rembg_seed': self.config.rembg_seed if self.config.deterministic_mode else None,
                'rembg_num_threads': self.config.rembg_num_threads, 'max_workers': self.config.max_workers,
                'save_format': self.config.save_format, 'max_file_size_bytes': self.config.max_file_size_bytes,
                'model_loaded': self._is_loaded}
    
    def is_rembg_available(self) -> bool:
        """Проверка доступности модели rembg"""
        return self._rembg_session is not None
    
    async def switch_mode(self, deterministic: bool):
        """
        Переключение режима работы (требует перезагрузки модели)
        """
        if self.config.deterministic_mode == deterministic:
            logger.info(f"Режим уже установлен: {'детерминированный' if deterministic else 'производительный'}")
            return
        
        self.config.deterministic_mode = deterministic
        # Перезагружаем сессию с новыми настройками
        # Сбрасываем загруженную модель и перезагружаем
        self._rembg_session = None
        self._is_loaded = False
        self._load_error = None
        if self._loading_task and not self._loading_task.done():
            self._loading_task.cancel()
        
        # Загружаем заново
        await self._ensure_rembg_loaded()
        
        mode_str = "детерминированный" if deterministic else "производительный"
        logger.info(f"Переключен режим: {mode_str}, threads={self.config.rembg_num_threads}")