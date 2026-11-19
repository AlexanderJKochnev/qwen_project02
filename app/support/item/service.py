# app.support.item.service.py
import asyncio
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple, Type, Union

# from sqlalchemy.sql.elements import Label
from fastapi import BackgroundTasks, HTTPException, Request
from loguru import logger  # noqa: F401
from openai import AsyncOpenAI
from pydantic import TypeAdapter
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config.database.seaweed_async import SeaweedFSManager

# from app.core.schemas.base import PaginatedResponse
from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
)
from app.core.services.array_service import ArrayService
from app.core.services.chimera_service import ChimeraService
from app.core.services.search_service import SearchCHService, SearchService
from app.core.services.service import Service
from app.core.services.splade_search_service import InvertedSparseSearch
from app.core.types import ModelType
from app.core.utils.alchemy_utils import transform, transform_list_view
from app.core.utils.background_tasks import background
from app.core.utils.common_utils import (
    flatten_dict_with_localized_fields,
    localized_field_with_replacement,
)  # , delta_data
from app.core.utils.image_utils import get_default_image
from app.core.utils.pydantic_utils import (
    get_field_name,
    inst_dict,
    list_dict,
    make_paginated_response,
)
from app.core.utils.reindexation import extract_text_ultra_fast
from app.support import Drink, Item
from app.support.drink.repository import DrinkRepository
from app.support.drink.schemas import DrinkCreate, DrinkUpdate
from app.support.drink.service import DrinkService
from app.support.item.repository import ItemRepository
from app.support.item.schemas import (
    ItemCreate,
    ItemCreatePreact,
    ItemCreateRelation,
    ItemDetailManyToManyLocalized,
    ItemListView,
    ItemRead,
    ItemUpdate,
    ItemUpdatePreact,
)  # ItemApiLangNonLocalized, ItemApiLangLocalized, ItemApiLang,

_REINDEX_LOCK = asyncio.Lock()


itemdetailmanytomanylocalized = get_field_name(ItemDetailManyToManyLocalized)
ItemListViewAdapter: TypeAdapter = TypeAdapter(List[ItemListView])


class ItemService(
    InvertedSparseSearch,
    ArrayService,
    SearchService,
    SearchCHService,
    ChimeraService,
    Service,
):
    default = ["vol", "drink_id"]
    repository = ItemRepository
    model = Item
    BATCH_SIZE = 1500  # Оптимально для баланса память/скорость

    @classmethod
    def convert_list_instance_to_list_view(
        cls, request: Request, items: List[ModelType], lang: str
    ):
        items: List[Dict] = list_dict(items)
        language = cls.lang_sorted(lang)
        default_image_id = get_default_image(request, 1)  # заглушка для thumbnails
        return [
            transform_list_view(item, tuple(language), default_image_id)
            for item in items
        ]

    @classmethod
    def _level_up_(cls, lang_prefixes: list, item: dict) -> dict:
        """
        внутренний метод
        перенос вложенных словарей на верхний уровень (drink -> item)
        """
        try:
            extra = [f"description{lang}" for lang in lang_prefixes]
            if drink := item.pop("drink"):
                drink.pop("id", None)
                # вложенные в drink словари тоже на верхний уровень
                for key in (
                    "subcategory.category",
                    "site.subregion.region",
                    "site.subregion.region.country",
                ):
                    tmp = drink
                    for k in key.split("."):
                        tmp = tmp.get(k)
                    for x in extra:
                        tmp.pop(x, None)
                    drink[k] = tmp
                item.update(drink)
            return item
        except Exception as e:
            logger.error(f"app.support.item.service._level_up_.error: {e}")

    @classmethod
    def add_manytomany_fields(cls, item: dict, lang_prefixes: list) -> dict | None:
        """
        добавляет food и varietals в api и detail views
        """
        try:
            dict_lang: dict = {}
            for field in itemdetailmanytomanylocalized:
                match field:
                    case "pairing":
                        pairing: list = []
                        tmp: list = item.get("food_associations")
                        if tmp and isinstance(tmp, (list, tuple)) and tmp != [None]:
                            for food_dict in tmp:
                                if tf := localized_field_with_replacement(
                                    food_dict, "name", lang_prefixes, "food"
                                ):
                                    pairing.append(tf.get("food"))
                        dict_lang.update({"pairing": pairing})
                    case "varietal":
                        tmp = item.get("varietal_associations")
                        varietal: list = []
                        if tmp and isinstance(tmp, (list, tuple)) and tmp != [None]:
                            for varietal_dict in tmp:
                                if sf := varietal_dict.get("varietal"):
                                    if tf := localized_field_with_replacement(
                                        sf, "name", lang_prefixes, "varietal"
                                    ):
                                        xf = tf.get("varietal")
                                        if percent := varietal_dict.get("percentage"):
                                            xf = f"{xf} {percent:.0f} %"
                                        varietal.append(xf)
                        dict_lang.update({"varietal": varietal})
                    case _:
                        pass  # do nothing
            return dict_lang
        except Exception as e:
            print(f"add_manytomany_fields.{e}")
            print(f"{item.get('foods')=} food")
            print(f"{item.get('varietal_associations')=} varietalds")
            return None

    @classmethod
    def _process_item_localization(
        cls, item: dict, lang: str, fields_to_localize: list = None
    ):
        """
        Внутренний метод для обработки локализации одного элемента
        на входе dict в котором один из элементов Drink
        """
        if fields_to_localize is None:
            fields_to_localize = ["title", "country", "subcategory"]
        # Применим функцию локализации
        localized_result = flatten_dict_with_localized_fields(
            item, fields_to_localize, lang  # localized_data,
        )

        # Добавим остальные поля
        localized_result["id"] = item["id"]
        localized_result["vol"] = item["vol"]
        localized_result["image_id"] = item["image_id"]

        return localized_result

    @classmethod
    async def get_list_view(
        cls,
        request,
        lang: str,
        session: AsyncSession,
        limit: int = 20,
    ):
        """Получение списка элементов для ListView с локализацией"""
        items: List[ModelType] = await cls.repository.get_list_view(session, limit)
        return cls.convert_list_instance_to_list_view(request, items, lang)

    @classmethod
    async def get_list_view_page(
        cls,
        request,
        page: int,
        page_size: int,
        session: AsyncSession,
        lang: str = "en",
    ):
        """Получение списка элементов для ListView с пагинацией и локализацией"""
        skip = (page - 1) * page_size
        items, total = await cls.repository.get_list_view_page(skip, page_size, session)
        result = cls.convert_list_instance_to_list_view(request, items, lang)
        return make_paginated_response(result, total, page, page_size)

    @classmethod
    async def get_detail_view(
        cls,
        request: Request,
        lang: str,
        id: int,
        session: AsyncSession,
    ):
        """Получение детального представления элемента с локализацией"""
        item_instance = await cls.repository.get_detail_view(id, session)
        # item: dict = item_instance.to_dict()
        item: dict = inst_dict(item_instance)
        if not item:  # если ничего нет
            return None
        # задаем порядок замещения пустых полей
        language = cls.lang_sorted(lang)
        default_image_id = get_default_image(request, 0)  # заглушка для thumbnails
        item = transform(item, tuple(language), default_image_id)
        # список всех локализованных полей приложения
        return item

    @classmethod
    async def create_relation(
        cls,
        data: ItemCreateRelation,
        session: AsyncSession,
        **kwargs,
    ) -> Type[ModelType] | dict:
        kwargs["parent"] = "drink"
        kwargs["parent_repo"] = DrinkRepository
        kwargs["parent_model"] = Drink
        kwargs["parent_service"] = DrinkService
        return await super().create_relation(data, session, **kwargs)

    @classmethod
    async def create_item_drink(
        cls,
        data: ItemCreatePreact,
        session: AsyncSession,
    ) -> ItemRead:
        """
        item_drink_data, ItemRepository, Item, session
        """
        try:
            data_dict = data.model_dump(exclude_unset=True)
            drink_service = DrinkService

            result, created = await drink_service.create(data_dict, session)
            data_dict["drink_id"] = result.id
            item = ItemCreate(**data_dict)
            item_instance, new = await cls.get_or_create(item, session)
            return item_instance
        except Exception as e:
            raise Exception(e)

    @classmethod
    async def update_item_drink(
        cls,
        request: Request,
        id: int,
        data: ItemUpdatePreact,
        background_tasks: BackgroundTasks,
        session: AsyncSession,
    ) -> bool:
        """
        обновление item, включая drink
        """
        data_dict = data.model_dump()
        item_id = id
        drink_service = DrinkService
        if data.drink_action == "create":
            drink = DrinkCreate.model_validate(data_dict)
            result, created = await drink_service.create(drink, session)
            data_dict["drink_id"] = result.id
        else:
            query = text("SELECT drink_id FROM items WHERE id = :id")
            res = await session.execute(query, {"id": item_id})
            drink_id = res.scalar()
            data_dict["drink_id"] = drink_id
            # update drink
            drink = DrinkUpdate.model_validate(data_dict)
            drink_dict = drink.model_dump(exclude_unset=True)
            result = await drink_service.patch(
                request, drink_id, drink, background_tasks, session
            )
            if not result.get("success"):
                raise HTTPException(
                    status_code=500,
                    detail=f"Не удалось обновить запись Drink {drink_id=}",
                )
        # обновление item
        item = ItemUpdate(**data_dict)
        item_dict = item.model_dump()
        item_instance = await cls.repository.get_by_id(item_id, session)
        if not item_instance:
            raise HTTPException(
                status_code=404, detail=f"Item records with {item_id=} not found"
            )
        result = await cls.repository.patch(item_id, item_dict, session)
        # await cls.pre_run_background_task(drink_id, background_tasks)
        await drink_service.pre_run_background_task(drink_id, background_tasks)
        return result

    """
    @classmethod
    async def direct_upload(cls, file_name: dict, session: AsyncSession,
                            image_service: ArrayService) -> dict:
        try:
            # получаем список кортежей (image_name, image_id)
            result: dict = {'total_input': 0,
                            'count_of_added_records': 0,
                            'error': [],
                            'error_nmbr': 0}
            # image_list = await image_service.get_images_list_after_date()
            for n, data in read_convert_json(file_name):
                result['total_input'] = result.get('total_input', 0) + 1
                instance = ItemCreateRelation.validate(data)
                # присваиваем значение image_id
                image_path = instance.image_path
                image_id = await image_service.get_id_by_filename(image_path)
                if not image_id:
                    raise Exception(f'{image_path=}======')
                instance.image_id = image_id
                data = instance.model_dump(exclude_unset=True, exclude_none=True)
                try:
                    new_instance, new = await cls.create_relation(instance, ItemRepository, Item, session)
                    new_instance = await cls.get_by_id(new_instance.id, ItemRepository, Item, session)
                    new1 = ItemReadRelation.validate(new_instance)
                    new2 = new1.model_dump(exclude_unset=True, exclude_none=True)
                    diff = DeepDiff(new2, data,
                                    exclude_paths=["root['price']", "root['id']",
                                                   "root['drink']['id']",
                                                   "root['drink']['foods']",
                                                   "root['drink']['varietals']"]
                                    )
                    if diff:
                        print('исходные данные')
                        jprint(data)
                        print('сохраненный результат')
                        jprint(new2)
                        raise Exception(f'Ошибка сохранения записи uid {data.get("image_path")}'
                                        f'{diff}')
                    result['count_of_added_records'] = result.get('count_of_added_records', 0) + int(new)
                except ValidationError as exc:
                    jprint(data)
                    for error in exc.errors():
                        print(f"  Место ошибки (loc): {error['loc']}")
                        print(f"  Сообщение (msg): {error['msg']}")
                        print(f"  Тип ошибки (type): {error['type']}")
                        # input_value обычно присутствует в словаре ошибки
                        if 'input_value' in error:
                            print(f"  Некорректное значение (input_value): {error['input_value']}")
                        print("-" * 20)
                    assert False, 'ошибка валидации в методе ItemService.direct_upload'
                except Exception as e:
                    print(f'error: {e}')
                    result['error'] = result.get('error', []).append(instance.image_path)
                    result['error_nmbr'] = len(result.get('error', 0))
            return result
        except Exception as exc:
            print(f'{exc=}')
    """

    @classmethod
    async def get_one(cls, id: int, session: AsyncSession) -> Dict[str, Any]:
        """
        Получение одной записи по ID
        """
        instance = await cls.repository.get_by_id(id, session)
        if instance is None:
            raise HTTPException(
                status_code=404, detail=f"Запрашиваемый файл {id} не найден на сервере"
            )
        # item_dict: dict = obj.to_dict()
        item_dict: dict = instance.to_dict_fast()
        drink: dict = item_dict.pop("drink")
        item_dict["drink_id"] = drink.pop("id")
        varietal_associations = drink.pop("varietal_associations", [])
        if varietal_associations:
            varietals = [
                {"id": item.get("varietal_id"), "percentage": item.get("percentage")}
                for item in varietal_associations
                if item
            ]
            drink["varietals"] = varietals
        food_associations = drink.pop("food_associations", [])
        if food_associations:
            foods = [{"id": item.get("food_id")} for item in food_associations if item]
            drink["foods"] = foods
        item_dict.update(drink)
        return item_dict

    @classmethod
    @background
    async def run_reindex_worker(cls, session_factory, force_all: bool = False):
        """DELETE ?"""
        async with session_factory() as session:
            # 1. Получаем СТРИМ всех ID и контента, которые нужно обновить
            # Это гарантирует, что мы пройдем по списку ОДИН РАЗ
            stmt = select(Item).options(selectinload(Item.drink))
            # if not force_all:
            #     stmt = stmt.where(or_(Item.word_hashes == None, func.cardinality(Item.word_hashes) == 0))

            result_stream = await session.stream(stmt)
            batch_count = 0
            async for row in result_stream:
                item = row[0]
                if item.drink:
                    drink_dict = item.drink.to_dict()
                    content = extract_text_ultra_fast(drink_dict, cls.skip_keys)

                    # логика
                    item.search_content = content.lower()
                    batch_count += 1

                # Коммитим каждые 1500 записей
                if batch_count >= cls.BATCH_SIZE:
                    await session.commit()
                    logger.info(
                        f"run_reindex_worker. Зафикисирован батч: {cls.BATCH_SIZE} записей"
                    )
                    batch_count = 0
                    # После коммита объекты в сессии инвалидируются,
                    # стрим продолжит работу со следующими

            await session.commit()  # финальный остаток
            logger.success("индексация завершена")

    @classmethod
    async def execute_smart_search(
        cls,
        request,
        query: str,
        limit: int,
        page: int,
        top_n_tokens: int,
        min_token_weight: float,
        session,
        lang: str,
    ) -> List[dict]:
        if not query:
            return []
        # получение списка СЮДА ВСТАВЛЯЕМ   CLICK
        # service = InvertedSparseSearch
        offset = (page - 1) * limit
        res: Dict = await cls.splade_search_ids(
            query, limit, offset, top_n_tokens, min_token_weight
        )
        """
        "items": items,
        "total": total,
        "pages": pages,
        """
        response = res.get("items")
        total_pages = res.get("pages")

        ids: List = [d.get("id", None) for d in response]
        items: List[ModelType] = await cls.repository.get_list_view_by_ids(ids, session)
        return cls.convert_list_instance_to_list_view(request, items, lang)

    @classmethod
    async def execute_smart_search_page(
        cls,
        request,
        lang: str,
        query: str,
        session: AsyncSession,
        limit: int,
        page: int,
    ) -> Dict:
        offset = (page - 1) * limit
        if not query:
            # full search
            items, total = await cls.repository.get_list_view_page(
                offset, limit, session
            )
            total_pages = (total + limit - 1) // limit
        else:
            res: Dict = await cls.splade_search_ids(query, limit, offset)
            """
                    "items": items,
                    "total": total,
                    "pages": pages,
                    """
            response = res.get("items")
            total_pages = res.get("pages")

            ids: List = [d.get("id", None) for d in response]
            items: List[ModelType] = await cls.repository.get_list_view_by_ids(
                ids, session
            )

        result = cls.convert_list_instance_to_list_view(request, items, lang)
        return {"items": result, "total_pages": total_pages}
        """
                {"items": [...],
                 "total_pages": total_pages,   # ceil(total_count / limit)
                }
        """

    @classmethod
    async def add_image_by_fid(
        cls,
        request,
        id: int,
        fid: str,
        action: int,
        session: AsyncSession,
        click_repo: ClickHouseRepository,
        fs: SeaweedFSManager,
    ) -> bytes:
        """
        добавление нового изображения
        1. поиск fid_thumb by fid
        2. действие в зависимости от action
        action: 0: стереть все существующие поставит первым
                1: поставить первым - остальные сдвинуть
                2: поставить в конец
        """
        result: dict = await click_repo.get_by_id("fid", fid, ["fid", "fid_thumb"])
        if result:
            fid_thumb = result.get("fid_thumb")
        else:
            raise Exception(f"thumbnail not found for image {fid}")
        new_element = [fid, fid_thumb]
        match action:
            case 0:
                result: list = await cls.repository.replace_array(
                    id, new_element, "seaweed_fids", session
                )
            case 1:
                result: list = await cls.repository.add_first_to_array(
                    id, new_element, "seaweed_fids", session
                )
            case _:
                result: list = await cls.repository.add_to_array(
                    id, new_element, "seaweed_fids", session
                )
        image_bytes = await fs.download(fid)
        return image_bytes

    @classmethod
    async def search_fuzzy(
        cls,
        session: AsyncSession,
        request: Request,
        search_phrase: str,
        limit: int = 20,
        offset: int = 0,  # отсчет начинается с 1 страницы
    ) -> Tuple[List[int], int]:
        """
        это поисковый двигатель: актуален для справочников
        для drink itmes -переопределеить
        возвращает список ids и общее кол-во записей
        """
        res: Dict = await cls.splade_search_ids(search_phrase, limit, 0)
        response = res.get("items")
        total = res.get("total")
        ids: List = [d.get("id", None) for d in response]
        return ids, total
        # response = (
        #     await cls.splade_search_ids(query, limit, top_n_tokens, min_token_weight)
        # ).get("result")
        # ids: list = [x[0] for x in response]

        return await cls.repository.search(search_phrase, offset, limit, session)
