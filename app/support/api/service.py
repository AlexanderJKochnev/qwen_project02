# app.support.api.service.py
# from pydantic import TypeAdapter
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, Request
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.project_config import settings
from app.core.repositories.clickhouse_repository import ClickHouseRepositoryFactory
from app.core.types import ModelType
from app.core.utils.alchemy_utils import transform_api_list_view
from app.core.utils.common_utils import camel_to_enum, localized_field_with_replacement
from app.core.utils.converters import str_to_ids_sorted
from app.core.utils.image_utils import get_default_image
from app.core.utils.pydantic_utils import (
    get_field_name,
    inst_dict,
    list_dict,
    make_paginated_response,
)
from app.support.item.model import Item
from app.support.item.repository import ItemRepository
from app.support.item.schemas import (
    ItemApiLangLocalizedInterim,
    ItemApiLangNonLocalized,
)
from app.support.item.service import ItemService

language: list = settings.LANGUAGES
# список языковых суффиксов
# lang_prefixes: list = cls.lang_suffix_list(language)
def_lang = settings.DEFAULT_LANG
# словарь {'en': ['', '_ru': '_fr'],...}
# списки языков отсортированы в порядке очередности замены для каждого языка
# lang_dict = lang_suffix_dict(language)
itemapilangnonlocalized = get_field_name(ItemApiLangNonLocalized)
itemapilanglocalized = get_field_name(ItemApiLangLocalizedInterim)


class ApiService(ItemService):
    model = Item
    repository = ItemRepository

    @classmethod
    def __api_view__(cls, item: dict) -> dict:
        """
        логика метода get_api_view
        """
        try:
            # задаем порядок замещения пустых полей
            # перенос вложенных словарей на верхний уровень (drink -> root)
            item = cls._level_up_(cls.lang_suffix_list(language), item)
            item["changed_at"] = item.pop("updated_at")
            result: dict = {}
            # добавление корневых не локализованных полей
            # country enum - только на англ enum
            # category - только на англ enum
            root_fields = settings.api_root_fields
            # add root fields
            for key in root_fields:
                if val := item.get(key):
                    if key == "category":
                        if val.get("name") in ("Wine", "wine"):
                            val = item.get("subcategory")
                        if val.get("name") in ("Other", "other"):
                            item["type"] = item.get("subcategory")
                    if isinstance(val, (float, Decimal)):
                        val = f"{val:.03g}"
                    elif isinstance(val, dict):
                        val = camel_to_enum(val.get("name"))
                    result[key] = val
            # try:
            # add localized fields:
            lang_dict = cls.lang_suffix_dict(language)
            for key, lang_suff in lang_dict.items():
                dict_lang = {}
                # add non-localized subfields to localized fields
                for k in itemapilangnonlocalized:
                    v = item.get(k)
                    if isinstance(v, (float, Decimal)):
                        v = f"{v:.03g}"
                    dict_lang[k] = v
                # add localized subfields to localized fields
                for k in itemapilanglocalized:
                    if k == "site":  # вложенные сущности
                        site = item.get("site")
                        subregion = site.get("subregion")
                        region = subregion.get("region")
                        lf = localized_field_with_replacement(
                            region, "name", lang_suff, "region"
                        )
                        lt = localized_field_with_replacement(
                            subregion, "name", lang_suff, "subregion"
                        )
                        lf["region"] = (
                            f"{lf['region']}. {lt['subregion']}".replace("None", "")
                            .replace("..", ".")
                            .strip()
                        )
                    elif k == "type":  # subcategory for other
                        if subcategory := item.get("subcategory"):
                            if (
                                (category := subcategory.get("category"))
                                and (cat_name := category.get("name"))
                            ) and (cat_name in ("Wine", "wine")):
                                continue
                            lf = localized_field_with_replacement(
                                subcategory, "name", lang_suff, k
                            )
                    else:
                        lf = localized_field_with_replacement(item, k, lang_suff)
                    if lf:
                        dict_lang.update(lf)
                # add many-to-many fields
                many_to_many = cls.add_manytomany_fields(item, lang_suff)
                dict_lang.update(many_to_many)
                result[key] = dict_lang
                # validated_result = ItemApiLang.model_validate(dict_lang)
                # result[key] = validated_result.model_dump(exclude_none=True, exclude_unset=True)
            return result
        except Exception as e:
            print(f'__api_view__.error {e} {item.get("id")=}')
            raise HTTPException(status_code=503, detail=f"error.__api_view__.{e}")

    @classmethod
    def convert_list_api_view(
        cls, request: Request, items: List[ModelType], cnv: bool = True
    ) -> List[Dict[str, Any]]:
        """
        cnv
        """
        api_view = transform_api_list_view
        lang_prefixes = cls.lang_suffix_list(language)
        default_image_id = get_default_image(request, 1)  # заглушка для thumbnails
        if cnv:
            cleaned_list = [
                api_view(inst_dict(item), def_lang, lang_prefixes, default_image_id)
                for item in items
            ]
        else:
            cleaned_list = [
                api_view(item, def_lang, lang_prefixes, default_image_id)
                for item in items
            ]
        # result = ItemApiAdapter.validate_python([api_view(item.to_dict()) for item in items])
        # cleaned_list = [item.model_dump(exclude_none=True, exclude_defaults=True) for item in result]
        return cleaned_list

    @classmethod
    async def get_item_api_view(cls, request: Request, id: int, session: AsyncSession):
        """
        Получение представления элемента с локализацией by lang
        и fid изображения/дефолтного изображения
        """
        default_image_id = get_default_image(request, 0)
        item_instance: ModelType = await cls.repository.get_detail_view(id, session)
        if not item_instance:
            return None
        item: dict = inst_dict(item_instance)
        # result: dict = cls.__api_view__(item)
        result: dict = transform_api_list_view(
            item, def_lang, cls.lang_suffix_list(language), default_image_id
        )
        return result

    @classmethod
    async def get_list_api_view(
        cls,
        request: Request,
        after_date: datetime,
        session: AsyncSession,
    ):
        """Получение списка элементов для api view"""
        items = await cls.repository.get_all(after_date, session)
        result = cls.convert_list_api_view(request, items)
        return result

    @classmethod
    async def get_list_api_view_page(
        cls,
        request: Request,
        ater_date: datetime,
        page: int,
        page_size: int,
        session: AsyncSession,
    ):
        """Получение списка элементов для ListView с пагинацией и локализацией"""
        skip = (page - 1) * page_size
        items, total = await cls.repository.get(ater_date, skip, page_size, session)
        default_image_id = get_default_image(request, 1)  # заглушка для thumbnails
        result = cls.convert_list_api_view(request, items)
        # result = []
        # for item in items:
        #     if item_dict := item.to_dict():
        #         result.append(cls.__api_view__(item_dict))
        return make_paginated_response(result, total, page, page_size)

    @classmethod
    async def get_list_api_view_ids(
        cls,
        request: Request,
        ids: str,
        session: AsyncSession,
    ):
        """Получение списка элементов для api view"""
        if not ids:
            return []

        ids_set = str_to_ids_sorted(ids)
        items = await cls.repository.get_by_ids(ids_set, session)
        default_image_id = get_default_image(request, 1)  # заглушка для thumbnails
        result = cls.convert_list_api_view(request, items)
        return result

    @classmethod
    async def execute_smart_search(
        cls,
        request: Request,
        query: str,
        # ch_repo_factory: ClickHouseRepositoryFactory,
        session: AsyncSession,
        limit: int = 20,
    ):
        """
        удалить. вместо него search_all
        """
        # список ВОТ СЮДА ВТЫКАЕМ НОВЫЙ ПОИСКОВИК !!!
        ids, _ = await cls.search_fuzzy(request, query, limit)
        """
        ids: list = await cls.search_items(
            request, query, limit, session
        )
        """
        items: List[ModelType] = await cls.repository.get_list_view_by_ids(ids, session)

        default_image_id = get_default_image(request, 1)
        result = [
            transform_api_list_view(
                item, def_lang, cls.lang_suffix_list(language), default_image_id
            )
            for item in list_dict(items)
        ]
        return result
        # query = query.replace('+', ' ')
        # items: List[dict] = await super().search_by_hash(query, Item, ItemRepository, session, limit, boost, penalty)
        # result = [transform_api_list_view(item, def_lang, cls.lang_suffix_list(
        #     language), default_image_id) for item in items]
        # return result

    @classmethod
    async def search_all(
        cls,
        request: Request,
        search: str,
        session: AsyncSession,
        limit: int = 20,
    ) -> Optional[List[Dict]]:
        """
        стандартный поиск с надстройками НА ЗАМЕНУ execute_smart_search
        """
        items = await super().search_all(request, search, session, limit)
        # дефолтное изображение
        default_image_id = get_default_image(request, 1)
        # преобращование результата
        result = [
            transform_api_list_view(
                item, def_lang, cls.lang_suffix_list(language), default_image_id
            )
            for item in items
        ]
        return result

    @classmethod
    async def get_by_id(
        cls,
        request: Request,
        id: int,
        session: AsyncSession,
    ) -> Optional[Dict]:
        """
        ЗАМЕНЯЕТ get_item_api_view
        """

        item_instance: ModelType = await cls.repository.get_by_id(id, session)
        if not item_instance:
            return None
        default_image_id = get_default_image(request, 0)

        item: dict = inst_dict(item_instance)
        # result: dict = cls.__api_view__(item)
        result: dict = transform_api_list_view(
            item, def_lang, cls.lang_suffix_list(language), default_image_id
        )
        return result

    @classmethod
    async def get_by_ids(
        cls,
        request: Request,
        ids: str,
        session: AsyncSession,
    ):
        """Переопределение стандартного метода. Получение списка элементов для api view
        super  не похоодит потому что здесь другое предобразование в словарь
        """
        if not ids:
            return []

        ids_set = str_to_ids_sorted(ids)
        items = await cls.repository.get_by_ids(ids_set, session)
        default_image_id = get_default_image(request, 1)  # заглушка для thumbnails
        result = cls.convert_list_api_view(request, items)
        return result
