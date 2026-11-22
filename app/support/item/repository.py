# app/support/Item/repository.py
from decimal import Decimal
from typing import Dict, List, Optional, Tuple, Union
from sqlalchemy.orm import aliased
from loguru import logger  # NOQA: F401
from sqlalchemy import (
    and_,
    column,
    Float,
    func,
    Integer,
    select,
    Select,
    text,
    update,
    values,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload

from app.core.config.project_config import settings
from app.core.exceptions import AppBaseException
from app.core.models.vector_tmp import Vector_tmp
from app.core.repositories.array_repository import ArrayRepository
from app.core.repositories.search_repository import SearchCHRepository, SearchRepository
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.types import ModelType
from app.core.utils.alchemy_utils import concat_row_columns, exclude_field_list
from app.support import (
    Category,
    Classification,
    Country,
    Designation,
    Source,
    Sweetness,
    Varietal,
    VintageConfig,
)
from app.support.drink.model import Drink
from app.support.drink.repository import DrinkRepository
from app.support.item.model import Item
from app.support.parcel.model import Site
from app.support.producer.model import Producer, ProducerTitle
from app.support.region.model import Region
from app.support.subcategory.model import Subcategory
from app.support.subregion.model import Subregion


class ItemRepository(ArrayRepository, SearchRepository, SearchCHRepository, Repository):
    model = Item
    field_separator = settings.field_separator

    @classmethod
    def from_clause(cls, *args, **kwargs) -> Tuple:
        """
        outejoin-s for orm to raw query
        статичская часть запроса - перед циклом
        """
        # ниже три переменные в которые нужно внести изменения что бы поддержать
        # в актуальном состоянии выборку select для индексирования текстовых полей
        i = aliased(Item, name="i")
        d = aliased(Drink, name="d")
        # src = aliased(Source, name="src")
        prod = aliased(Producer, name="prod")
        ptitle = aliased(ProducerTitle, name="ptitle")
        site = aliased(Site, name="site")
        subreg = aliased(Subregion, name="subreg")
        reg = aliased(Region, name="reg")
        country = aliased(Country, name="country")
        subcat = aliased(Subcategory, name="subcat")
        cat = aliased(Category, name="cat")
        sweet = aliased(Sweetness, name="sweet")
        desig = aliased(Designation, name="desig")
        vcfg = aliased(VintageConfig, name="vcfg")
        classif = aliased(Classification, name="classif")

        aliases = {
            "": i,
            "drink": d,
            # "drink.source": src,
            "drink.producer": prod,
            "drink.producer.producertitle": ptitle,
            "drink.site": site,
            "drink.site.subregion": subreg,
            "drink.site.subregion.region": reg,
            "drink.site.subregion.region.country": country,
            "drink.subcategory": subcat,
            "drink.subcategory.category": cat,
            "drink.sweetness": sweet,
            "drink.designation": desig,
            "drink.vintageconfig": vcfg,
            "drink.classification": classif,
        }

        _from_clause = (
            select(i)
            .outerjoin(d, i.drink)
            # .outerjoin(src, d.source)
            .outerjoin(prod, d.producer)
            .outerjoin(ptitle, prod.producertitle)
            .outerjoin(site, d.site)
            .outerjoin(subreg, site.subregion)
            .outerjoin(reg, subreg.region)
            .outerjoin(country, reg.country)
            .outerjoin(subcat, d.subcategory)
            .outerjoin(cat, subcat.category)
            .outerjoin(sweet, d.sweetness)
            .outerjoin(desig, d.designation)
            .outerjoin(vcfg, d.vintageconfig)
            .outerjoin(classif, d.classification)
        )
        # base = _from_clause.with_only_columns(i.id, cls.full_text(aliases, d))
        src = (
            _from_clause.with_only_columns(i.id, cls.full_text(aliases, d))
            # .where(i.id > last_id)
            # .order_by(i.id)
            # .limit(batch_size)
        )
        return src, aliases, i, d

    @classmethod
    def full_text(cls, aliases: dict, outer_drink):
        """
        полная агрегация
        """
        exclude_fields = settings.exclude_txt_fields
        varietal = DrinkRepository.varietal_agg(outer_drink)
        food = DrinkRepository.food_agg(outer_drink)
        parts = [
            concat_row_columns(alias, cls.field_separator, exclude_fields)
            for alias in aliases.values()
        ]
        return func.concat_ws(" ", *parts, varietal, food).label("full_text")

    @classmethod
    def get_query(cls):
        """создание запроса со связанными полями"""
        excl = exclude_field_list(Item, ("search_vector", "drink", "search_source"))
        subquery = DrinkRepository.get_selectin()
        query = select(Item).options(
            load_only(*excl), selectinload(Item.drink).options(*subquery)
        )
        return query

    @classmethod
    def get_query1(cls):
        """создание запроса со связанными полями"""
        excl = exclude_field_list(Item, ("search_vector", "drink", "search_source"))
        subquery = DrinkRepository.get_selectin()
        query = select(Item.id, Item.drink).options(
            load_only(*excl), selectinload(Item.drink).options(*subquery)
        )
        return query

    @classmethod
    def get_photo_query(cls) -> Select:
        """
        display_name for mobile search
        """
        try:
            query = (
                select(
                    Item.id,
                    func.coalesce(
                        Drink.display_name,
                        func.concat_ws(
                            ". ",
                            func.coalesce(Drink.title, Drink.title_ru, Drink.title_fr),
                            func.coalesce(
                                Drink.subtitle, Drink.subtitle_ru, Drink.subtitle_fr
                            ),
                            func.coalesce(
                                Producer.name, Producer.name_ru, Producer.name_fr
                            ),
                        ),
                    ).label("display_name"),
                )
                .join(Item.drink)
                .outerjoin(Drink.producer)
            )
            return query
        except Exception as e:
            logger.error(f"item get_photo_query.error: {e}")
            raise Exception

    @classmethod
    def get_repr_query(cls):
        """
        запроc для загрузки relationships полей испольуемых в query
        по умолчанию без них
        select(model).options(selectinload(model.drinks))
        """
        return select(Item).options(
            selectinload(Item.drink).options(
                load_only(Drink.display_name, Drink.title, Drink.subtitle)
            )
        )

    @classmethod
    def get_query_for_list_view(cls):
        """
        get_query для запроса list_view - без varietals & foods
        """
        query = select(Item).options(
            selectinload(Item.drink).options(
                selectinload(Drink.site)
                .selectinload(Site.subregion)
                .selectinload(Subregion.region)
                .selectinload(Region.country),
                selectinload(Drink.subcategory).selectinload(Subcategory.category),
                selectinload(Drink.sweetness),
                selectinload(Drink.food_associations),
                selectinload(Drink.varietal_associations),
                selectinload(Drink.source),
                selectinload(Drink.producer).selectinload(Producer.producertitle),
                selectinload(Drink.parcel),
                selectinload(Drink.designation),
                selectinload(Drink.classification),
                selectinload(Drink.vintageconfig),
            )
        )
        return cls.get_query()
        # return query

    @classmethod
    async def get_list_view(
        cls, session: AsyncSession, limit: int = 20
    ) -> List[ModelType]:
        """
        Получение списка элементов с плоскими полями для ListView
        почему не подходит core get_list?
        """
        try:
            query = cls.get_query_for_list_view().order_by(cls.model.id.asc())
            if limit:
                query = query.limit(limit)
            result = await session.execute(query)
            items = result.scalars().all()
            return items
        except Exception as e:
            raise AppBaseException(
                message=f"get_list_view.error; {str(e)}", status_code=404
            )

    @classmethod
    async def get_detail_view(cls, id: int, session: AsyncSession) -> ModelType | None:
        """Получение детального представления элемента для DetailView"""
        try:
            model = cls.model
            query = cls.get_query().where(model.id == id)
            result = await session.execute(query)
            item = result.scalar_one_or_none()
            if not item:
                return None
            return item
        except Exception as e:
            raise AppBaseException(
                message=f"get_detail_view.error; {str(e)}", status_code=404
            )

    @classmethod
    async def get_list_view_page(
        cls, skip: int, limit: int, session: AsyncSession
    ) -> Tuple[List[Dict], int]:
        """Получение списка элементов с плоскими полями для ListView с пагинацией"""
        try:
            query = cls.get_query_for_list_view().order_by(Item.id.asc())
            count_query = select(func.count()).select_from(Item)
            count_result = await session.execute(count_query)
            total = count_result.scalar()
            total_pages = total // limit
            query = query.offset(skip).limit(limit)
            result = await session.execute(query)
            items: List[Dict] = result.scalars().all()
            return items, total
        except Exception as e:
            raise AppBaseException(
                message=f"get_list_view_page.error; {str(e)}", status_code=404
            )

    @classmethod
    async def find_items_smart_page(
        cls,
        session: AsyncSession,
        query_data=None,
        # Передаем наш query_data вместо hashes
        last_score: Optional[Union[Decimal, str, float]] = None,
        last_id: Optional[int] = None,
        limit: int = 20,
        jump_pages: int = 5,
    ) -> Tuple[List[dict], List[dict]]:
        """
        Универсальный высокопроизводительный FTS поиск с умной пагинацией:
        1. Извлекает релевантность через ts_rank_cd для Сценариев 2 и 3.
        2. Реализует Keyset пагинацию по контракту Preact (Score + ID).
        3. Возвращает данные текущей страницы + якоря для быстрых прыжков.
        """
        ls_param = Decimal(str(last_score)) if last_score is not None else None
        total_needed = (limit * jump_pages) + 1

        # Режим "просмотра всех" (пустая строка поиска)
        is_full_scan = query_data is None

        if is_full_scan:
            # Упрощенный SQL для пустой строки поиска (оставляем БЕЗ ИЗМЕНЕНИЙ)
            query_sql = text("""
                        WITH scored_items AS (
                            SELECT i.id,
                                   1.00000000::numeric as score
                            FROM items i
                        ),
                        filtered_items AS (
                            SELECT * FROM scored_items
                            WHERE (CAST(:ls AS numeric) IS NULL OR (
                                score < CAST(:ls AS numeric) OR
                                (score = CAST(:ls AS numeric) AND id >= CAST(:li AS bigint))
                            ))
                        ),
                        ranked_items AS (
                            SELECT *, row_number() OVER (ORDER BY score DESC, id) as rn
                            FROM filtered_items
                            LIMIT :total_needed
                        )
                        SELECT * FROM ranked_items WHERE rn <= :limit
                        UNION ALL
                        SELECT * FROM ranked_items WHERE rn % :limit = 1 AND rn > 1
                        ORDER BY score DESC, id
                    """)
            params = {
                "limit": limit,
                "total_needed": total_needed,
                "ls": ls_param,
                "li": last_id,
            }

        else:
            # Не пустой запрос. В зависимости от Сценария (1, 2, 3) подставляем логику в CTE
            # Сценарий 1 ранжируем как пустой запрос (score=1.0, сортировка по id)
            # Сценарии 2 и 3 ранжируем по реальному ts_rank_cd

            if query_data.scenario == 1:
                score_select = "1.00000000::numeric as score"
                where_clause = "i.search_vector @@ to_tsquery('simple', :fts_query)"
            elif query_data.scenario == 2:
                score_select = "ROUND(ts_rank_cd(i.search_vector, to_tsquery('simple', :fts_query))::numeric, 8) as score"
                where_clause = "i.search_vector @@ to_tsquery('simple', :fts_query)"
            elif query_data.scenario == 3:
                score_select = "ROUND(ts_rank_cd(i.search_vector, to_tsquery('simple', :fts_query))::numeric, 8) as score"
                # В Сценарии 3 добавляем фильтрацию по LIKE в памяти для последнего недописанного слова
                where_clause = """
                        i.search_vector @@ to_tsquery('simple', :fts_query)
                        AND lower(i.search_content) LIKE :like_term
                    """

            query_sql = text(f"""
                        WITH scored_items AS (
                            SELECT i.id,
                                   {score_select}
                            FROM items i
                            WHERE {where_clause}
                        ),
                        filtered_items AS (
                            SELECT * FROM scored_items
                            WHERE (CAST(:ls AS numeric) IS NULL OR (
                                score < CAST(:ls AS numeric) OR
                                (score = CAST(:ls AS numeric) AND id <= CAST(:li AS bigint))
                            ))
                        ),
                        ranked_items AS (
                            SELECT *, row_number() OVER (ORDER BY score DESC, id DESC) as rn
                            FROM filtered_items
                            ORDER BY score DESC, id DESC
                            LIMIT :total_needed
                        )
                        SELECT * FROM ranked_items WHERE rn <= :limit
                        UNION ALL
                        SELECT * FROM ranked_items WHERE rn % :limit = 1 AND rn > 1
                        ORDER BY score DESC, id DESC
                    """)

            params = {
                "fts_query": query_data.fts_query,
                "like_term": (
                    f"%{query_data.like_term.lower()}%"
                    if query_data.like_term
                    else None
                ),
                "limit": limit,
                "total_needed": total_needed,
                "ls": ls_param,
                "li": last_id,
            }

        # Выполнение SQL
        result = await session.execute(query_sql, params)
        rows = result.mappings().all()
        # Формируем ID для второго этапа и якоря (БЕЗ ИЗМЕНЕНИЙ — контракт сохранен)
        current_page_data = [
            (r["id"], float(r["score"])) for r in rows if r["rn"] <= limit
        ]
        anchors = [
            {
                "page_offset": r["rn"] // limit,
                "last_score": str(r["score"]),
                "last_id": r["id"],
            }
            for r in rows
            if r["rn"] > limit
        ]
        items = await cls.get_full_items(session, current_page_data)
        return items, anchors

    @classmethod
    async def get_full_items(cls, session: AsyncSession, id_score_pairs: list[tuple]):
        if not id_score_pairs:
            return []

        # Создаем временную таблицу в памяти запроса из пар (id, score)
        # Это позволит нам заджойниться на них и сохранить сортировку
        v = values(
            column("id", Integer),
            column("score", Float),  # или Numeric
            name="target_data",
        ).data(id_score_pairs)

        # Берем ваш базовый запрос со всеми связями
        stmt = cls.get_query()

        # Присоединяем наши ID и Score
        stmt = stmt.join(v, Item.id == v.c.id)

        # Сортируем по score и id из нашей временной таблицы
        stmt = stmt.order_by(v.c.score.desc(), v.c.id.desc())

        res = await session.execute(stmt)
        # Возвращаем уникальные объекты (если есть связи lazy=selectin, это важно)
        return res.unique().scalars().all()
        # return list_dict(res.unique().scalars().all())

    @classmethod
    async def get_list_view_by_ids(
        cls, ids: list, session: AsyncSession
    ) -> Optional[List[ModelType]]:
        """
        получение списка элементов с плоскими полями для ListView
        по списку ids - УДАЛИТЬ - ЗАМЕНА get_by_ids
        """
        model = cls.model
        query = (
            cls.get_query_for_list_view()
            .where(model.id.in_(ids))
            .order_by(func.array_position(ids, model.id))
            # .order_by(model.id.asc())
        )
        result = await session.execute(query)
        items = result.scalars().all()
        return items

    @classmethod
    async def get_by_ids3(
        cls, ids_sorted: Tuple[int, ...], session: AsyncSession
    ) -> Optional[List[ModelType]]:
        """
        DEPRECATED. see core get_by_ids
        get records by ids tuple
        получение с сортировкой по списку ids_sorted (должен содержать только уникальные элементы)
        СОРТИРОВКА РЕЗУЛЬТАТА СООТВЕСТВУЕТ ПОРЯДКУ В ИСХОДНОМ ids_sorted
        """
        model = cls.model
        stmt = (
            cls.get_query_for_list_view()
            .where(model.id.in_(ids_sorted))
            .order_by(func.array_position(ids_sorted, model.id))
        )
        result: Optional[List[ModelType]] = await cls.nonpagination(stmt, session)
        return result

    # ------- одноразовые и тестирование ------
    @classmethod
    async def get_item_drink(cls, session: AsyncSession):
        """
        получение items with drink only для переноса картинок из mongo в seaweed
        УДАЛИТЬ после импорта
        """
        # query = select(Item).options(selectinload(Item.drink)).where(Item.image_id != '69be8dcf9d1415cddd3420d8')
        stmt = text("""  SELECT i.id, i.image_id, concat(d.title, ', ', d.subtitle)
                    FROM items AS i
                    JOIN drinks AS d ON i.drink_id = d.id
                    WHERE i.image_id != '69be8dcf9d1415cddd3420d8'
                    AND (i.seaweed_fids IS NULL OR array_length(i.seaweed_fids, 1)
                    IS NULL OR array_length(i.seaweed_fids, 1) = 0)
                    ORDER BY id;
                """)
        result = await session.execute(stmt)
        items_list = result.mappings().all()
        return items_list

    @classmethod
    async def get_item_drink2(cls, session: AsyncSession):
        """
        получение items with drink only для переноса картинок из mongo в seaweed
        УДАЛИТЬ после импорта
        """
        # query = select(Item).options(selectinload(Item.drink)).where(Item.image_id != '69be8dcf9d1415cddd3420d8')
        stmt = text("""  SELECT i.id, i.seaweed_fids[1]
                         FROM items AS i
                         JOIN drinks AS d ON i.drink_id = d.id
                         WHERE array_length(i.seaweed_fids, 1) IS NOT NULL
                         ORDER BY id;
                    """)
        result = await session.execute(stmt)
        items_list = result.mappings().all()
        # id, fid
        return items_list

    @classmethod
    async def get_item_drink3(cls, session: AsyncSession):
        """
        получение items with drink only для переноса картинок из mongo в seaweed
        для записи webp (seaweed_fids[1][2] заполнен
        """
        # query = select(Item).options(selectinload(Item.drink)).where(Item.image_id != '69be8dcf9d1415cddd3420d8')
        stmt = text("""
                SELECT i.id, i.image_id, concat(d.title, ', ', d.subtitle)
                FROM items AS i
                JOIN drinks AS d ON i.drink_id = d.id
                WHERE i.image_id != '69be8dcf9d1415cddd3420d8'
                AND array_length(i.seaweed_fids, 1) = 2
                ORDER BY id LIMIT 40;
            """)
        result = await session.execute(stmt)
        items_list = result.mappings().all()
        # id, fid
        return items_list
