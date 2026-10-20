# app.support.vllm.repository.py
from typing import Any, Dict, List, Type

from loguru import logger
from sqlalchemy import column, func, select, union
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.repositories.sqlalchemy_repository import Repository
from app.core.types import ModelType
from app.core.utils.ahocorasick import get_loaded_extractor_tasks, refresh_extractor
from app.core.utils.common_utils import jprint
from app.support import Drink
from app.support.vllm.model import (DrinkTranslateScore, TmpTranslate, TranslateHelper, TranslateRawData, )


class VllmRepository:
    pass


class TranslateRawDataRepository(Repository):
    model = TranslateRawData

    @classmethod
    def get_selectin(cls):
        return (
            selectinload(TranslateRawData.drink).selectinload(Drink.subcategory),
            selectinload(TranslateRawData.prompt),
            selectinload(TranslateRawData.writerrule),
            selectinload(TranslateRawData.proption),
        )

    @classmethod
    def get_query(cls):
        """Добавляем загрузку связи с relationships
        Обратить внимание! для последовательной загрузки использовать точку.
        параллельно запятая
        """
        return select(TranslateRawData).options(*cls.get_selectin())


class TmpTranslateRepository(Repository):
    model = TmpTranslate


class DrinkTranslateScoreRepository(Repository):
    model = DrinkTranslateScore


class TranslateHelperRepository(Repository):
    model = TranslateHelper

    @classmethod
    async def refresh_corasick(cls, session: AsyncSession, origin: str = None, destin: str = None):
        """
        обновление боров ахо карасика
        'translator_{lang_origin}_{lang_destin}'
        если origin: str = None, destin: str = None - перегружает все aho
        если нет - только те что изменились
        """
        # активные боры 'translator_{lang_origin}_{lang_destin}', 'cleaner'
        if not all((origin, destin)):
            boras: list = get_loaded_extractor_tasks()
        else:
            task_type = f"translator_{origin}_{destin}"
            boras: list = (a for a in get_loaded_extractor_tasks() if a == task_type)
        for key in boras:
            if key == "cleaner":
                db_filter = {"shit": True}
            else:
                s = key.split("_")
                db_filter = {"shit": False, "origin": s[-2], "destin": s[-1]}
            # logger.warning(f"{key=}, {db_filter}=")
            await refresh_extractor(task_type=key, session=session, db_filter=db_filter)
        # await refresh_extractor(task_type='cleaner', session=session, db_filter={'shit': True})
        # await refresh_extractor(task_type='translator', session=session, db_filter={'shit': False})

    @classmethod
    async def create(
        cls, obj: Type[ModelType], session: AsyncSession
    ) -> ModelType:
        result = await super().create(obj, session)
        await cls.refresh_corasick(session)
        return result

    @classmethod
    async def patch(
        cls, id: int, data: Dict[str, Any], session: AsyncSession
    ) -> bool:  # Union[ModelType, dict, None]:
        try:
            result = await super().patch(id, data, session)
            await cls.refresh_corasick(session)
            return result
        except Exception as e:
            logger.error(f'TmpTranslateRepository.patch.error: {e}')
            return False

    @classmethod
    async def delete(cls, obj: Type[ModelType], session: AsyncSession) -> bool:
        result = await super().delete(obj, session)
        await cls.refresh_corasick(session)
        return result

    @classmethod
    async def bulk_create_no_return(
        cls, data: List[Dict], session: AsyncSession
    ):
        result = await super().bulk_create(data, session)
        await cls.refresh_corasick(session)
        return

    @classmethod
    async def search_all(
        cls, search: str, session: AsyncSession, limit: int = 20
    ) -> List:
        model = cls.model
        stmt = select(model).where(TranslateHelper.word.icontains(search))
        """
        stmt = select(User).where(
                or_(
                        User.name.ilike(f"%{search_term}%"),
                        func.array_to_string(User.tags, ',').ilike(f"%{search_term}%")
                        )
                )
        """
        return await cls.nonpagination(stmt, session)

    @classmethod
    async def upsert_translate_helpers(cls,
            session: AsyncSession,
            origin: str,
            destin: str,
            source: dict[str, set[str]],
            ) -> bool:
        """
            обновление базы данных новыми парами
            source: {origin: Set[translate, translate, ...]}
            если есть новое слово - добавляет
            если слова уже существуют - обновляет новыми варинатами перевода
            с учетом языков
        """
        if not source:
            return False
        try:
            rows = [
                    {"word": word, "origin": origin, "destin": destin, "drow": sorted(drow_set)}
                    for word, drow_set in source.items()
                    ]
            rows_sorted: list[tuple[str, list[str]]] = [
                    (row["word"], row["drow"])
                    for row in sorted(rows, key=lambda r: len(r["drow"]))
                    ]
            jprint(rows_sorted)
            return True
            stmt = pg_insert(TranslateHelper).values(rows)
            stmt = stmt.on_conflict_do_update(
                    constraint="uq_translatehelper_word_origin_destin",
                    set_={
                            "drow": (
                                    select(func.array_agg(column("elem")))
                                    .select_from(
                                            union(
                                                    select(func.unnest(stmt.excluded.drow).label("elem")),
                                                    select(func.unnest(TranslateHelper.drow).label("elem")),
                                                    ).subquery()
                                            )
                                    .scalar_subquery()
                            )
                            },
                    )
            await session.execute(stmt)
            await session.commit()
            # обновляет активные словари
            await cls.refresh_corasick(session, origin, destin)
            return True
        except Exception as e:
            logger.error(f'upsert_translate_helpers.error: {e}')
            return False