# app/dependencies.py
from functools import lru_cache
from typing import Any, Awaitable, Callable, Dict, Optional, Union
from loguru import logger
from app.core.config.database.seaweed_async import SeaweedFSManager
from starlette.datastructures import State

# from app.core.config.database.redis_async import RedisManager
from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
    ClickHouseRepositoryFactory,
)
from clickhouse_connect.driver.asyncclient import AsyncClient as ClickAsyncClient
from redis.asyncio import Redis as AsyncRedis
from fastapi import Request

from app.core.services.seaweed_service import SeaweedsService
# from app.core.services.translate_service import TranslationService
# from app.core.repositories.clickhouse_repository import ClickHouseRepositoryFactory
from app.core.utils.translation_utils import fill_missing_translations


@lru_cache()
def get_ch_client(request) -> ClickAsyncClient:
    """Получение асинхронного клиента ClickHouse."""
    if isinstance(request):
        client = request.app.state.ch_client
    else:
        client = request.ch_client
    if client is None:
        raise RuntimeError("ClickHouse client not initialized")
    return client


def get_clickhouse_repository_factory(
    request,
) -> ClickHouseRepositoryFactory:
    """Фабрика для работы с любыми таблицами.
    пример:
    repo_factory: ClickHouseRepositoryFactory = Depends(get_clickhouse_repository_factory)
    repo = repo_factory.for_table('images_metadata')
    """
    if isinstance(request, Request):
        return request.app.state.ch_repo_factory
    else:
        return request.ch_repo_factory


def get_translator_func() -> (
    Callable[[Dict[str, Any], Optional[bool]], Awaitable[Dict[str, Any]]]
):
    return fill_missing_translations


async def get_translation_service(request):
    if isinstance(request, Request):
        service_manager = request.app.state.service_manager
    else:
        service_manager = request.service_manager
    return await service_manager.get("translation")


def get_redis_client(request: Request) -> AsyncRedis:
    """Отдать чистый асинхронный клиент Redis в эндпоинт."""
    redis_manager = request.app.state.redis_manager
    return redis_manager.get_async_client()


def get_swfs(request: Request) -> SeaweedFSManager | None:
    try:
        if isinstance(request, Request):
            return request.app.state.sw_manager
        return request.sw_manager
    except Exception as e:
        logger.error(f"SeaweedFSManager not found. {e}")
        return None


def get_seaweed_serice() -> SeaweedsService:
    return
    