# app/dependencies.py
from functools import lru_cache
from typing import Any, Awaitable, Callable, Dict, Optional

import httpx
from loguru import logger
from openai import AsyncOpenAI

from app.core.config.database.click_async import ch_manager
from app.core.config.database.laya_async import laya_provider
from app.core.config.database.openai_async import openai_provider
from app.core.config.database.seaweed_async import SeaweedFSManager, sw_manager

# from app.core.config.database.redis_async import RedisManager
from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
    ClickHouseRepositoryFactory,
)
from clickhouse_connect.driver.asyncclient import AsyncClient as ClickAsyncClient
from redis.asyncio import Redis as AsyncRedis
from fastapi import Depends, Request

from app.core.services.seaweed_service import SeaweedsService
from app.core.utils.translation_utils import fill_missing_translations


def get_ch_client(request=None) -> ClickAsyncClient:
    """Универсальное получение клиента. Поддерживает FastAPI (через request) и вызовы напрямую."""
    if ch_manager.client is None:
        raise RuntimeError("ClickHouse client not initialized")
    return ch_manager.client


def get_clickhouse_repository_factory(request=None) -> ClickHouseRepositoryFactory:
    """Фабрика для работы с любыми таблицами.
    пример:
    repo_factory: ClickHouseRepositoryFactory = Depends(get_clickhouse_repository_factory)
    repo = repo_factory.for_table('images_metadata')
    """
    return ch_manager.repo_factory
    # return request.app.state.ch_repo_factory


def get_translator_func() -> (
    Callable[[Dict[str, Any], Optional[bool]], Awaitable[Dict[str, Any]]]
):
    return fill_missing_translations


async def get_translation_service(request: Request):
    service_manager = request.app.state.service_manager
    return await service_manager.get("translation")


def get_redis_client(request: Request) -> AsyncRedis:
    """Отдать чистый асинхронный клиент Redis в эндпоинт."""
    redis_manager = request.app.state.redis_manager
    return redis_manager.get_async_client()


def get_swfs(request=None) -> SeaweedFSManager:
    """Универсальная зависимость для SeaweedFSManager"""
    return sw_manager


def get_seaweeds_service(
    fs=Depends(get_swfs), click_repo_factory=Depends(get_clickhouse_repository_factory)
) -> SeaweedsService:
    """Инжектирует менеджеры FastAPI в конструктор сервиса."""
    return SeaweedsService(fs=fs, click_repo_factory=click_repo_factory)


async def get_openai_client() -> AsyncOpenAI:
    """
    Зависимость, возвращающая лениво инициализированный клиент OpenAI.
    применение: openai_client: AsyncOpenAI = Depends(get_openai_client))
    """
    return await openai_provider.get_client()


async def get_laya_client() -> httpx.AsyncClient:
    """
    Зависимость, возвращающая лениво инициализированный httpx-клиент.
    Применение: client: httpx.AsyncClient = Depends(get_laya_client))
    """
    return await laya_provider.get_client()
