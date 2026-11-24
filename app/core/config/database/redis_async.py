# app.core.config.databse.redis_async.py
import asyncio
import logging
import pickle
from typing import Any, Dict, Optional
from redis.asyncio import ConnectionPool, Redis as AsyncRedis

from app.core.config.project_config import settings

logger = logging.getLogger(__name__)


class RedisManager:
    _instance: Optional["RedisManager"] = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self._host: str = settings.REDIS_HOST
        self._port: int = settings.REDIS_PORT
        self._password: str = settings.REDIS_PWD
        self._threshold: float = settings.SIMILARITY_THRESHOLD
        self._num_perm: int = settings.NUM_PERM

        self.pool: Optional[ConnectionPool] = None
        self._connect_lock = asyncio.Lock()
        self._initialized = True

    async def connect(self):
        """Асинхронная инициализация пула с защитой от race condition."""
        if self.pool is not None:
            return

        async with self._connect_lock:
            if self.pool is not None:
                return

            pool = ConnectionPool(
                host=self._host,
                port=self._port,
                password=self._password,
                db=0,
                decode_responses=False,  # False для хранения сырых байтов
                max_connections=20,
            )
            async_client = AsyncRedis(connection_pool=pool)
            try:
                await async_client.ping()
                self.pool = pool
                logger.info("✅ Redis connected successfully")
            except Exception as e:
                await pool.disconnect()
                logger.error(f"❌ Redis connection failed: {e}")
                raise e

    async def disconnect(self):
        """Асинхронное закрытие всех соединений."""
        if self.pool:
            await self.pool.disconnect()
            self.pool = None
            logger.info("🛑 Redis pool disconnected")

    async def get_async_client(self) -> AsyncRedis:
        """Возвращает асинхронный клиент, лениво инициализируя пул."""
        if self.pool is None:
            await self.connect()
        return AsyncRedis(connection_pool=self.pool)

    # --- Универсальные методы для словарей ---

    async def save_temp_dict(
        self, key: str, data: Dict[str, Any], ttl: int = 300
    ) -> None:
        """
        Сериализует словарь с сохранением всех типов (int, bytes, str) и сохраняет с TTL.
        # 1. Сохранение в convert_image:
            await RedisManager().save_temp_dict(
                key=f"temp_img:{image_hash}",
                data={
                    "id": user_id,  # int
                    "full_img": full_bytes,  # bytes
                    "thumb_img": thumb_bytes,  # bytes
                },
                ttl=300,
            )


        """
        client = await self.get_async_client()
        # protocol=5 передает большие объекты bytes без лишнего копирования в памяти
        packed_data = pickle.dumps(data, protocol=pickle.HIGHEST_PROTOCOL)
        await client.set(name=key, value=packed_data, ex=ttl)

    async def get_temp_dict(self, key: str) -> Optional[Dict[str, Any]]:
        """
        Возвращает словарь в исходном виде со всеми типами данных.
        # 2. Получение в save_image:
            data = await RedisManager().get_temp_dict(f"temp_img:{image_hash}")
            if not data:
                raise HTTPException(status_code=404, detail="Not found or expired")

            # Все типы уже восстановлены автоматически:
            user_id: int = data["id"]
            full_img: bytes = data["full_img"]
            thumb_img: bytes = data["thumb_img"]
        """
        client = await self.get_async_client()
        raw_data = await client.get(key)

        if raw_data is None:
            return None
        return pickle.loads(raw_data)

    async def delete_temp_key(self, key: str) -> None:
        """
        Удаляет ключ из Redis.
        await RedisManager().delete_temp_key(f"temp_img:{image_hash}")
        """
        client = await self.get_async_client()
        await client.delete(key)
