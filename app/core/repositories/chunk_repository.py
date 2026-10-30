# app.core.repositorues.chunk_repository.py
"""
репозиторий для массвых операций с чанками
"""

from typing import Type

from loguru import logger
from sqlalchemy import Result, Select
from sqlalchemy.dialects import postgresql

from app.core.types import ModelType


class ChunkRepository:
    model: Type[ModelType]

    @classmethod
    async def __fetch_chunk__(
        cls, session, last_id: int, q: Select, chunk_size: int
    ) -> Result:
        """
        запрос данных из PG чанками
        q - select со всеми фильтрами
        сдвиг не по offset а по last_id
        возвращает Result
        ЗАТЕМ в зависимости от содержанея select можно преобраовать в
        преобразовать в список кортежей (если select содержит несколько полей) data.all()
        преобразовать в список словарей data.mapping.all()
        """

        if last_id is not None:
            q: Select = q.where(cls.model.id > last_id).where(cls.model.id < 1000)
        q = q.order_by(cls.model.id).limit(chunk_size)
        compiled_pg = q.compile(dialect=postgresql.dialect())
        logger.critical(str(compiled_pg))
        print("\n--- PARAMETERS ---")
        print(compiled_pg.params)
        # return (await session.execute(q)).all()  # список кортежей
        # return (await session.execute(q)).mappings().all()  # список словарей
        return await session.execute(q)  # объект Result
