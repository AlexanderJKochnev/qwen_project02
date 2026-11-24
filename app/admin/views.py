# app.admin.views.py
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import anyio
import httpx
from loguru import logger  # NOQA; F401
from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, noload, Session
from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.templating import Jinja2Templates
from starlette_admin import CustomView, RequestAction
from starlette_admin.contrib.sqla import ModelView as CoreModelView
from starlette_admin.fields import (
    BooleanField,
    ColorField,
    DateTimeField,
    EnumField,
    FileField,
    HasMany,
    HasOne,
    IntegerField,
    PasswordField,
    RelationField,
    StringField,
    TextAreaField,
)
from starlette_admin.helpers import not_none

from app.admin.core import (
    HandBooksFieldsCore,
    HandBooksFieldsCoreFree,
    ProtectedSeaweedImageField,
)
from app.core.config.database.seaweed_async import SeaweedFSManager
from app.core.config.project_config import settings
from app.core.enum import Lang2
from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
    ClickHouseRepositoryFactory,
)
from app.core.services.chimera_service import ChimeraService
from app.core.utils.ahocorasick import refresh_all_active_aho
from app.core.utils.pydantic_utils import get_service
from app.dependencies import get_clickhouse_repository_factory, get_swfs
from app.support import (
    Body,
    Category,
    Classification,
    Country,
    Designation,
    Glassware,
    Item,
    Parcel,
    Producer,
    ProducerTitle,
    Region,
    Scale,
    Site,
    Source,
    Subcategory,
    Subregion,
    Superfood,
    VintageConfig,
)


class ModelView(CoreModelView):

    def __init__(self, *args, parent_app=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.parent_app = parent_app

    async def _populate_obj(
        self,
        request: Request,
        obj: Any,
        data: Dict[str, Any],
        is_edit: bool = False,
    ) -> Any:
        """
        ДОДЕЛАТЬ:
        ДОБАВЛЕНИЕ: - пока только 2 кратинки - нужно неограниченное
        УДАЛЕНИЕ: -  удаляет все а не только помеченное
        создает объект на базе модели из словаря
        здесь включаем бизнес логику для обработки словаря в нормальные данные
        0. Имя поля для сохранения изображений
        1. Найти в цикле FileField поля
        2. Получить тэги
        3. Получить value, should_be_deleted
        4. Передать в
        """
        app = self.parent_app
        image_field = settings.IMAGE_FIELD
        ch_repo_factory: ClickHouseRepositoryFactory = (
            get_clickhouse_repository_factory()
        )
        # ch_repo: ClickHouseRepository = ch_repo_factory.for_table("images_metadata")
        fs_manager: SeaweedFSManager = get_swfs()
        # processor_type: int = 4  # LOSSLESS
        # full: bool = True  # вернет полное изображение
        images_fids: dict = {}
        service: ChimeraService = get_service(self.model)
        logger.warning(f"{obj.__repr__()=}")
        current_images: list = getattr(
            obj, image_field
        )  # существующие назначенные картинки
        logger.pretty(data, title="data")
        for field in self.get_fields_list(request, request.state.action):
            name, value = field.name, data.get(field.name)
            logger.warning(f"{name=},  {value=}")
            if isinstance(field, FileField):
                # это обработка изображений и файлов
                """
                суффикc в name (_00, _02, ...) - индекс fid в seaweed_fids (0, 2, 4, ...)
                если should_be_deleted=true: пара значений в seaweed_fids начиная с этого индекса удаляется
                со сдвигом оставшихся значений вперед
                """
                fid_index = int(name.rsplit("_", 1)[-1])
                value, should_be_deleted = not_none(value)
                if should_be_deleted:
                    images_fids[fid_index] = None
                else:
                    if value is not None:
                        tag: str = self.__tage_generator__(data, value)
                        fids: Tuple[str, str] = (
                            await service.save_image_to_sea_starlette(
                                value, tag, ch_repo_factory, fs_manager
                            )
                        )
                        if fids:
                            images_fids[fid_index] = fids
            else:

                setattr(obj, name, value)
            if images_fids:
                logger.warning(f"{image_field}: {images_fids}")
                # список [fids, fids_thumb, fids, ...]
                fids: List = [x for v in images_fids.values() if v for x in v]
                current_images.extend(fids)
                unique_items = list(dict.fromkeys(current_images))
                setattr(obj, image_field, unique_items)
        return obj

    def __tage_generator__(self, data: dict, value: UploadFile):
        """
        генератор тэгов для изображений
        по умолчанию - оригинальное имя файла
        переписать для каждого view если не так
        """
        return value.filename


class AutoView(ModelView):
    pass


class ProtectedSeaweedMediaView(CustomView):
    def __init__(self, seaweed_base_url: str, **kwargs: Any):
        # Убеждаемся, что адрес SeaweedFS заканчивается на слэш
        self.seaweed_base_url = seaweed_base_url.rstrip("/") + "/"

        super().__init__(
            path="/protected-seaweed-media/{filename}",
            name="protected_media",
            add_to_menu=False,  # Скрываем из бокового меню админки
            **kwargs,
        )

    async def render(self, request: Request, templates: Jinja2Templates) -> Response:
        # Не проверяем сессионную авторизацию текущего пользователя в админке
        # logger.info(f'{request.state=}')
        # Считываем параметры
        filename = request.path_params.get("filename")
        content_type = request.query_params.get("content_type", "image/jpeg")

        # Ссылка на файл в самом SeaweedFS
        seaweed_file_url = f"{self.seaweed_base_url}{filename}"

        # Стримим файл напрямую из SeaweedFS в браузер клиента чанками
        async def stream_file():
            async with httpx.AsyncClient() as client:
                async with client.stream("GET", seaweed_file_url) as r:
                    if r.status_code != 200:
                        return
                    async for chunk in r.aiter_bytes():
                        yield chunk

        return StreamingResponse(stream_file(), media_type=content_type)


class UserAdminView(ModelView):
    # Явно декларируем поля для форм и таблиц с правильными типами из starlette_admin.fields
    fields = [
        IntegerField("id", label="ID"),
        StringField("username", label="Имя пользователя", required=True),
        StringField("email", label="Email"),
        # PasswordField("hashed_password", label="Пароль", exclude_from_list=True),
        BooleanField("is_active", label="Активен"),
        BooleanField("is_superuser", label="Суперпользователь"),
        DateTimeField("delete_time", label="Дата удаления"),
    ]

    # Исключаем автоинкрементный ID из формы создания/редактирования
    form_exclude_fields = ["id"]

    # Включаем живой поиск по ключевым полям в таблице
    searchable_fields = ["username", "email"]

    # Разрешаем фильтрацию по статусам
    filterable_fields = ["is_active", "is_superuser"]


core_fields = HandBooksFieldsCore(0)
drink_fields = HandBooksFieldsCore(1)
core_fields_free = HandBooksFieldsCoreFree(0)  # для моделей с составным индексом


class BaseModelView(ModelView):
    """
    ?
    """

    async def render(self, request, obj, field):
        # Если поле - это отношение, пробуем получить строковое представление
        if isinstance(field, HasOne) and obj is not None:
            value = getattr(obj, field.identity, None)
            if value is not None and hasattr(value, "__str__"):
                return str(value)
        return await super().render(request, obj, field)


class SubcategoryView(ModelView):
    pk_attr = "id"
    fields = core_fields_free()
    fields.insert(
        2,
        HasOne(
            "category",
            # identity="category",
            searchable=True,
        ),
    )
    fields.insert(
        1,
        ColorField(
            "color",
            label="Color",
            display_template="displays/color.html",
            help_text="Цвет фона на изображении",
        ),
    )
    # fields.insert(3, HasMany('drinks', identity='drink', exclude_from_list=True, exclude_from_detail=False,
    #                          exclude_from_create=True
    #                          ))
    # добавление в сортировку HasOne Fields
    sortable_fields: list = [field.name for field in fields if field.orderable]
    sortable_field_mapping = {
        "category": Category.name,
    }

    async def find_by_pks(self, request: Request, pks: List[Any]) -> List[Any]:
        session = request.state.session

        try:
            int_pks = [int(pk) for pk in pks]
        except (ValueError, TypeError):
            int_pks = pks

        stmt = (
            super()
            .get_list_query(request)
            .where(self.model.id.in_(int_pks))
            .options(
                joinedload(
                    self.model.category
                ),  # Принудительно асинхронно соединяем категорию
                noload(self.model.drinks),  # По-прежнему намертво блокируем напитки
            )
        )

        result = await session.execute(stmt)
        return result.scalars().unique().all()

    def get_list_query(self, request: Request = None):
        """
        ПРОВЕРИТЬ И УДАЛИТЬ
        На всякий случай отключаем JOIN и для обычной таблицы со списком подкатегорий
        """
        query = super().get_list_query(request) if request else super().get_list_query()
        query = query.options(
            joinedload(self.model.category), noload(self.model.drinks)
        )
        return query

    async def find_all(
        self,
        request: Request,
        skip: int = 0,
        limit: int = 100,
        where: Union[Dict[str, Any], str, None] = None,
        order_by: Optional[List[str]] = None,
    ) -> Sequence[Any]:
        session: Union[Session, AsyncSession] = request.state.session

        # 1. Берем базовый запрос из get_list_query (там уже должен быть noload на drinks)
        stmt = self.get_list_query(request).offset(skip)
        if limit > 0:
            stmt = stmt.limit(limit)

        # Получаем класс модели Категории динамически
        CategoryModel = self.model.category.property.mapper.class_

        # 2. Модифицируем логику фильтрации WHERE
        if where is not None:
            if isinstance(where, dict):
                # Если это стандартный поиск по полям, проверяем, не ищет ли админка по тексту
                # Обычно для Select2 приходит что-то вроде {"name": {"ilike": "%текст%"}}
                search_term = None
                if "name" in where and isinstance(where["name"], dict):
                    search_term = where["name"].get("ilike") or where["name"].get(
                        "like"
                    )

                if search_term:
                    # Если обнаружен текстовый поиск, делаем JOIN и перезаписываем условие на OR
                    stmt = stmt.join(self.model.category)
                    where_clause = or_(
                        self.model.name.ilike(search_term),
                        CategoryModel.name.ilike(search_term),
                    )
                else:
                    # Во всех остальных случаях используем оригинальный построитель
                    from starlette_admin.contrib.sqla.helpers import build_query

                    where_clause = build_query(where, self.model)
            else:
                # Если пришла чистая строка (Глобальный полнотекстовый поиск админки)
                stmt = stmt.join(self.model.category)
                search_pattern = f"%{where}%"
                where_clause = or_(
                    self.model.name.ilike(search_pattern),
                    CategoryModel.name.ilike(search_pattern),
                )

            stmt = stmt.where(where_clause)

        # 3. Оригинальная сортировка
        stmt = self.build_order_clauses(request, order_by or [], stmt)

        # 4. Оригинальная загрузка связей БЕЗ тяжелого drinks
        # Мы явно пропускаем поле 'drinks', чтобы админка не сделала ему joinedload
        for field in self.get_fields_list(request, RequestAction.LIST):
            if isinstance(field, RelationField):
                if field.name == "drinks":
                    stmt = stmt.options(noload(self.model.drinks))
                else:
                    stmt = stmt.options(joinedload(getattr(self.model, field.name)))

        # 5. Оригинальное выполнение запроса
        if isinstance(session, AsyncSession):
            return (await session.execute(stmt)).scalars().unique().all()
        return (
            (await anyio.to_thread.run_sync(session.execute, stmt))
            .scalars()
            .unique()
            .all()
        )


class CategoryView(ModelView):
    pk_attr = "id"
    identity = "category"
    fields = core_fields()
    fields.insert(
        1,
        ColorField(
            "color",
            label="Color",
            display_template="displays/color.html",
            help_text="Цвет фона на изображении",
        ),
    )
    fields.insert(
        3, HasMany("subcategories", identity="subcategory", exclude_from_list=True)
    )


class CountryView(ModelView):
    pk_attr = "id"
    fields = core_fields()
    fields.insert(3, HasMany("regions", identity="region", exclude_from_list=True))


class RegionView(ModelView):
    pk_attr = "id"
    fields = core_fields_free()
    fields.insert(2, HasOne("country", identity="country", orderable=True))
    fields.insert(
        3, HasMany("subregions", identity="subregion", exclude_from_list=True)
    )
    # добавление в сортировку HasOne Fields
    sortable_fields: list = [field.name for field in fields if field.orderable]
    sortable_field_mapping = {
        "country": Country.name,
    }

    def _get_geo_options(self):
        """
        Вспомогательный метод для построения правильной и быстрой загрузки.
        Загружает всю цепочку за 1 запрос и блокирует тяжелые напитки.
        """
        return [  # Цепочка жадной загрузки: Site -> Subregion -> Region -> Country
            joinedload(self.model.country)
        ]

    async def find_by_pks(self, request: Request, pks: List[Any]) -> List[Any]:
        """
        Метод для точечных запросов (например, ?select2=true&pks=3)
        """
        session = request.state.session

        try:
            int_pks = [int(pk) for pk in pks]
        except (ValueError, TypeError):
            int_pks = pks

        stmt = (
            super()
            .get_list_query(request)
            .where(self.model.id.in_(int_pks))
            .options(*self._get_geo_options())
            # Применяем оптимизацию связей
        )

        result = await session.execute(stmt)
        return result.scalars().unique().all()

    async def find_all(
        self,
        request: Request,
        skip: int = 0,
        limit: int = 100,
        where: Union[Dict[str, Any], str, None] = None,
        order_by: Optional[List[str]] = None,
    ) -> Sequence[Any]:
        session: Union[Session, AsyncSession] = request.state.session

        stmt = self.get_list_query(request).offset(skip)
        if limit > 0:
            stmt = stmt.limit(limit)

        # Динамически получаем классы связанных моделей для построения JOIN и условий поиска
        CountryModel = self.model.country.property.mapper.class_

        # Перехватываем текстовый поиск
        if where is not None:
            if isinstance(where, dict):
                search_term = None
                if "name" in where and isinstance(where["name"], dict):
                    search_term = where["name"].get("ilike") or where["name"].get(
                        "like"
                    )

                if search_term:
                    # Для сквозного поиска делаем последовательные JOIN всех таблиц
                    stmt = stmt.join(self.model.country)

                    where_clause = or_(
                        self.model.name.ilike(search_term),  # Поиск по имени сайта
                        CountryModel.name.ilike(search_term),  # Поиск по стране
                    )
                else:
                    from starlette_admin.contrib.sqla.helpers import build_query

                    where_clause = build_query(where, self.model)
            else:
                # Глобальный полнотекстовый поиск (пришла чистая строка)
                stmt = stmt.join(self.model.country)
                search_pattern = f"%{where}%"
                where_clause = or_(
                    self.model.name.ilike(search_pattern),
                    CountryModel.name.ilike(search_pattern),
                )

            stmt = stmt.where(where_clause)

        stmt = self.build_order_clauses(request, order_by or [], stmt)

        # Принудительно накатываем гео-опции поверх структуры запроса
        stmt = stmt.options(*self._get_geo_options())

        if isinstance(session, AsyncSession):
            return (await session.execute(stmt)).scalars().unique().all()
        return (
            (await anyio.to_thread.run_sync(session.execute, stmt))
            .scalars()
            .unique()
            .all()
        )


class SubregionView(ModelView):
    pk_attr = "id"
    fields = core_fields_free()
    fields.insert(2, HasOne("region", identity="region", orderable=True))
    fields.insert(3, HasMany("sites", identity="site", exclude_from_list=True))
    # добавление в сортировку HasOne Fields
    sortable_fields: list = [field.name for field in fields if field.orderable]
    sortable_field_mapping = {
        "region": Region.name,
    }

    def _get_geo_options(self):
        """
        Вспомогательный метод для построения правильной и быстрой загрузки.
        Загружает всю цепочку за 1 запрос и блокирует тяжелые напитки.
        """
        return [  # Цепочка жадной загрузки: Site -> Subregion -> Region -> Country
            joinedload(self.model.region).joinedload(
                self.model.region.property.mapper.class_.country
            ),
        ]

    async def find_by_pks(self, request: Request, pks: List[Any]) -> List[Any]:
        """
        Метод для точечных запросов (например, ?select2=true&pks=3)
        """
        session = request.state.session

        try:
            int_pks = [int(pk) for pk in pks]
        except (ValueError, TypeError):
            int_pks = pks

        stmt = (
            super()
            .get_list_query(request)
            .where(self.model.id.in_(int_pks))
            .options(*self._get_geo_options())
            # Применяем оптимизацию связей
        )

        result = await session.execute(stmt)
        return result.scalars().unique().all()

    async def find_all(
        self,
        request: Request,
        skip: int = 0,
        limit: int = 100,
        where: Union[Dict[str, Any], str, None] = None,
        order_by: Optional[List[str]] = None,
    ) -> Sequence[Any]:
        session: Union[Session, AsyncSession] = request.state.session

        stmt = self.get_list_query(request).offset(skip)
        if limit > 0:
            stmt = stmt.limit(limit)

        # Динамически получаем классы связанных моделей для построения JOIN и условий поиска
        RegionModel = self.model.region.property.mapper.class_
        CountryModel = RegionModel.country.property.mapper.class_

        # Перехватываем текстовый поиск
        if where is not None:
            if isinstance(where, dict):
                search_term = None
                if "name" in where and isinstance(where["name"], dict):
                    search_term = where["name"].get("ilike") or where["name"].get(
                        "like"
                    )

                if search_term:
                    # Для сквозного поиска делаем последовательные JOIN всех таблиц
                    stmt = stmt.join(self.model.region).join(RegionModel.country)

                    where_clause = or_(
                        self.model.name.ilike(search_term),  # Поиск по имени сайта
                        RegionModel.name.ilike(search_term),  # Поиск по региону
                        CountryModel.name.ilike(search_term),  # Поиск по стране
                    )
                else:
                    from starlette_admin.contrib.sqla.helpers import build_query

                    where_clause = build_query(where, self.model)
            else:
                # Глобальный полнотекстовый поиск (пришла чистая строка)
                stmt = stmt.join(self.model.region).join(RegionModel.country)
                search_pattern = f"%{where}%"
                where_clause = or_(
                    self.model.name.ilike(search_pattern),
                    RegionModel.name.ilike(search_pattern),
                    CountryModel.name.ilike(search_pattern),
                )

            stmt = stmt.where(where_clause)

        stmt = self.build_order_clauses(request, order_by or [], stmt)

        # Перезаписываем автоматические joinedload админки, защищая поле 'drinks'
        """
        for field in self.get_fields_list(request, RequestAction.LIST):
            if isinstance(field, RelationField):
                if field.name == "drinks":
                    stmt = stmt.options(noload(self.model.drinks))
                else:
                    # Для всех остальных полей оставляем дефолтное поведение,
                    # но подмешиваем наши оптимизированные гео-опции
                    stmt = stmt.options(joinedload(getattr(self.model, field.name)))
        """

        # Принудительно накатываем наши гео-опции поверх структуры запроса
        stmt = stmt.options(*self._get_geo_options())

        if isinstance(session, AsyncSession):
            return (await session.execute(stmt)).scalars().unique().all()
        return (
            (await anyio.to_thread.run_sync(session.execute, stmt))
            .scalars()
            .unique()
            .all()
        )


class SiteView(ModelView):
    pk_attr = "id"
    fields = core_fields_free()
    fields.insert(2, HasOne("subregion", identity="subregion", orderable=True))
    fields.insert(
        3,
        HasMany(
            "drinks", identity="drink", exclude_from_list=True, exclude_from_detail=True
        ),
    )
    # добавление в сортировку HasOne Fields
    sortable_fields: list = [field.name for field in fields if field.orderable]
    sortable_field_mapping = {"subregion": Subregion.name}

    def _get_geo_options(self):
        """
        Вспомогательный метод для построения правильной и быстрой загрузки.
        Загружает всю цепочку за 1 запрос и блокирует тяжелые напитки.
        """
        return [  # Цепочка жадной загрузки: Site -> Subregion -> Region -> Country
            joinedload(self.model.subregion)
            .joinedload(self.model.subregion.property.mapper.class_.region)
            .joinedload(
                self.model.subregion.property.mapper.class_.region.property.mapper.class_.country
            ),
            # Намертво отключаем загрузку напитков, чтобы избежать декартова произведения
            noload(self.model.drinks),
        ]

    async def find_by_pks(self, request: Request, pks: List[Any]) -> List[Any]:
        """
        Метод для точечных запросов (например, ?select2=true&pks=3)
        """
        session = request.state.session

        try:
            int_pks = [int(pk) for pk in pks]
        except (ValueError, TypeError):
            int_pks = pks

        stmt = (
            super()
            .get_list_query(request)
            .where(self.model.id.in_(int_pks))
            .options(*self._get_geo_options())
            # Применяем оптимизацию связей
        )

        result = await session.execute(stmt)
        return result.scalars().unique().all()

    async def find_all(
        self,
        request: Request,
        skip: int = 0,
        limit: int = 100,
        where: Union[Dict[str, Any], str, None] = None,
        order_by: Optional[List[str]] = None,
    ) -> Sequence[Any]:
        session: Union[Session, AsyncSession] = request.state.session

        stmt = self.get_list_query(request).offset(skip)
        if limit > 0:
            stmt = stmt.limit(limit)

        # Динамически получаем классы связанных моделей для построения JOIN и условий поиска
        SubregionModel = self.model.subregion.property.mapper.class_
        RegionModel = SubregionModel.region.property.mapper.class_
        CountryModel = RegionModel.country.property.mapper.class_

        # Перехватываем текстовый поиск
        if where is not None:
            if isinstance(where, dict):
                search_term = None
                if "name" in where and isinstance(where["name"], dict):
                    search_term = where["name"].get("ilike") or where["name"].get(
                        "like"
                    )

                if search_term:
                    # Для сквозного поиска делаем последовательные JOIN всех таблиц
                    stmt = (
                        stmt.join(self.model.subregion)
                        .join(SubregionModel.region)
                        .join(RegionModel.country)
                    )

                    where_clause = or_(
                        self.model.name.ilike(search_term),  # Поиск по имени сайта
                        SubregionModel.name.ilike(search_term),  # Поиск по субрегиону
                        RegionModel.name.ilike(search_term),  # Поиск по региону
                        CountryModel.name.ilike(search_term),  # Поиск по стране
                    )
                else:
                    from starlette_admin.contrib.sqla.helpers import build_query

                    where_clause = build_query(where, self.model)
            else:
                # Глобальный полнотекстовый поиск (пришла чистая строка)
                stmt = (
                    stmt.join(self.model.subregion)
                    .join(SubregionModel.region)
                    .join(RegionModel.country)
                )
                search_pattern = f"%{where}%"
                where_clause = or_(
                    self.model.name.ilike(search_pattern),
                    SubregionModel.name.ilike(search_pattern),
                    RegionModel.name.ilike(search_pattern),
                    CountryModel.name.ilike(search_pattern),
                )

            stmt = stmt.where(where_clause)

        stmt = self.build_order_clauses(request, order_by or [], stmt)

        # Перезаписываем автоматические joinedload админки, защищая поле 'drinks'
        for field in self.get_fields_list(request, RequestAction.LIST):
            if isinstance(field, RelationField):
                if field.name == "drinks":
                    stmt = stmt.options(noload(self.model.drinks))
                else:
                    # Для всех остальных полей оставляем дефолтное поведение,
                    # но подмешиваем наши оптимизированные гео-опции
                    stmt = stmt.options(joinedload(getattr(self.model, field.name)))

        # Принудительно накатываем наши гео-опции поверх структуры запроса
        stmt = stmt.options(*self._get_geo_options())

        if isinstance(session, AsyncSession):
            return (await session.execute(stmt)).scalars().unique().all()
        return (
            (await anyio.to_thread.run_sync(session.execute, stmt))
            .scalars()
            .unique()
            .all()
        )


class ParcelView(ModelView):
    pk_attr = "id"
    fields = core_fields()
    fields.insert(
        3,
        HasMany(
            "drinks", identity="drink", exclude_from_list=True, exclude_from_detail=True
        ),
    )


class ProducerTitleView(ModelView):
    pk_attr = "id"
    fields = core_fields()
    fields.insert(3, HasMany("producers", identity="producer", exclude_from_list=True))


class ProducerView(ModelView):
    pk_attr = "id"
    fields = core_fields()
    fields.insert(2, HasOne("producertitle", identity="producertitle"))
    fields.insert(
        3,
        HasMany(
            "drinks", identity="drink", exclude_from_list=True, exclude_from_detail=True
        ),
    )
    # добавление в сортировку HasOne Fields
    sortable_fields: list = [field.name for field in fields if field.orderable]
    sortable_field_mapping = {
        "producertitle": ProducerTitle.name,
    }


# source


class SourceView(ModelView):
    pk_attr = "id"
    fields = core_fields()
    fields.insert(
        3,
        HasMany(
            "drinks", identity="drink", exclude_from_list=True, exclude_from_detail=True
        ),
    )


class SuperFoodView(ModelView):
    pk_attr = "id"
    fields = core_fields()
    fields.insert(3, HasMany("foods", identity="food", exclude_from_list=True))


class FoodView(ModelView):
    pk_attr = "id"
    fields = core_fields()
    fields.insert(2, HasOne("superfood", identity="superfood"))
    fields.insert(
        3, HasMany("drinks", identity="drink", exclude_from_list=True)
    )  # , exclude_from_detail=True))
    sortable_fields: list = [field.name for field in fields if field.orderable]
    sortable_field_mapping = {
        "superfood": Superfood.name,
    }


class VarietalView(ModelView):
    pk_attr = "id"
    fields = core_fields()
    fields.insert(
        3, HasMany("drinks", identity="drink", exclude_from_list=True)
    )  # , exclude_from_detail=True))


class HandbookView(ModelView):
    pk_attr = "id"
    fields = core_fields()


class DrinkVarietalView(ModelView):
    identity = "drink_varietal"
    label = "Пропорции сортов"
    # fields = ["drink_id", "varietal_id", "percentage", "drink", "varietal"]


class DrinkFoodView(ModelView):
    pk_attr = "id"
    identity = "drink_food"
    label = "Связи Напиток-Еда"
    fields = ["drink_id", "food_id", "drink", "food"]


class DrinkView(ModelView):
    pk_attr = "id"
    fields = drink_fields()
    extra_fields = [
        StringField(
            "display_name", label="Полное наименование", exclude_from_list=False
        ),
        HasOne("subcategory", identity="subcategory"),
        HasOne("site", identity="site", exclude_from_list=False),
        HasOne("parcel", identity="parcel", exclude_from_list=True),
        HasOne("producer", identity="producer"),
        HasOne("source", identity="source", exclude_from_list=True),
        HasOne("vintageconfig", identity="vintageconfig", exclude_from_list=True),
        HasOne("classification", identity="classification", exclude_from_list=True),
        HasOne("designation", identity="designation", exclude_from_list=True),
        HasOne("glassware", identity="glassware", exclude_from_list=True),
        HasOne("scale", identity="scale", exclude_from_list=True),
        HasOne("body", identity="body", exclude_from_list=True),
    ]
    many = [
        HasMany(
            "food_associations",
            identity="drink_food",  # Должно совпадать с identity у DrinkFoodView
            label="Связи с едой",
            exclude_from_list=True,
            exclude_from_detail=True,
            exclude_from_create=True,
            exclude_from_edit=True,
        ),
        HasMany(
            "foods",
            identity="food",  # Должно совпадать с identity у FoodView
            label="Блюда",
            exclude_from_list=True,
        ),
        HasMany(
            "varietal_associations",
            identity="drink_varietal",
            # Должно совпадать с identity у DrinkVarietalView
            label="Доли сортов",
            exclude_from_list=True,
        ),
        HasMany(
            "varietals",
            identity="varietal",  # Должно совпадать с identity у VarietalView
            label="Сорта винограда",
            exclude_from_list=True,
        ),
    ]
    items = HasMany("items", identity="item", exclude_from_list=True)
    extra_fields.extend(many)
    fields.insert(3, items)
    fields[4:4] = extra_fields
    sortable_fields: list = [field.name for field in fields if field.orderable]
    sortable_field_mapping = {
        "subcategory": Subcategory.name,
        "site": Site.name,
        "parcel": Parcel.name,
        "producer": Producer.name,
        "source": Source.name,
        "vintageconfig": VintageConfig.name,
        "classification": Classification.name,
        "designation": Designation.name,
        "glassware": Glassware.name,
        "scale": Scale.name,
        "body": Body.name,
    }


class ItemView(ModelView):
    fields = [
        "id",
        "drink",
        "vol",
        "price",
        ProtectedSeaweedImageField("admin_image_00", label="Image_1", model=Item),
        ProtectedSeaweedImageField(
            "admin_image_02", label="Image_2", model=Item, exclude_from_list=True
        ),
    ]
    select_related = ["subcategory", "subcategory.cate"]

    def __tage_generator__(self, data: dict, value: UploadFile):
        """
        генератор тэгов для изображений
        по умолчанию - оригинальное имя файла
        переписать для каждого view если не так
        """
        tmp = data.get("drink")
        vol = data.get("vol")
        if tmp:
            return f"{tmp}, {vol} l"
        return value.filename


class TranslateHelperView(ModelView):
    created_at = DateTimeField(
        "created_at",
        label="Дата создания",
        exclude_from_list=True,
        exclude_from_create=True,
        exclude_from_edit=True,
        orderable=True,
    )
    update_at = DateTimeField(
        "created_at",
        label="Дата обновления",
        exclude_from_list=True,
        exclude_from_create=True,
        exclude_from_edit=True,
        orderable=True,
    )
    shit = BooleanField(
        "shit",
        label="Cleaner",
        help_text="Да - строка является мусором и будет удалена, "
        "Нет - текст должен быть переведен",
    )
    word = StringField("word", label="Исходный текст", searchable=True, orderable=True)
    drow = (
        "drow"  # StringField("drow", label="Перевод", searchable=True, orderable=True)
    )
    origin = EnumField("origin", label="Исх язык", enum=Lang2)
    destin = EnumField("destin", label="Язык перевода", enum=Lang2)
    fields = ["id", word, drow, origin, destin, shit, created_at, update_at]
    # sortable_fields: list = [field.name for field in fields if field.orderable]
    # sortable_field_mapping = {"superfood": Superfood.name, }

    async def create(self, request: Request, data: Dict[str, Any]) -> Any:
        """добавляем функционал в create"""
        result = await super().create(request, data)
        session: Union[Session, AsyncSession] = request.state.session
        await refresh_all_active_aho(session)
        return result

    async def edit(self, request: Request, pk: Any, data: Dict[str, Any]) -> Any:
        result = await super().edit(request, pk, data)
        session: Union[Session, AsyncSession] = request.state.session
        await refresh_all_active_aho(session)
        return result

    async def delete(self, request: Request, pks: List[Any]) -> Optional[int]:
        result = await super().delete(request, pks)
        session: Union[Session, AsyncSession] = request.state.session
        await refresh_all_active_aho(session)


class PromptView(ModelView):
    created_at = DateTimeField(
        "created_at",
        label="Дата создания",
        exclude_from_list=True,
        exclude_from_create=True,
        exclude_from_edit=True,
        orderable=True,
    )
    update_at = DateTimeField(
        "created_at",
        label="Дата обновления",
        exclude_from_list=True,
        exclude_from_create=True,
        exclude_from_edit=True,
        orderable=True,
    )
    system_prompt = TextAreaField(
        "system_prompt",
        label="Роль",
        required=True,
        exclude_from_list=True,
        orderable=False,
    )

    fields = ["id", "role", system_prompt, "subcategory_ids", created_at, update_at]
