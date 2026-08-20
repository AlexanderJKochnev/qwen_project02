# app.admin.core.py
"""
core component of views
"""

from dataclasses import dataclass
from typing import Any

from loguru import logger  # NOQA: F401
from starlette.datastructures import URL
from starlette.requests import Request
from starlette_admin import (
    ColorField,
    DateTimeField,
    ImageField,
    IntegerField,
    RequestAction,
    StringField,
    TextAreaField,
)

from app.core.config.project_config import settings
from app.core.types import ModelType

IMAGE_BASE_URL = settings.VITE_API_URL


class HandBooksFieldsCore:
    """
    заготовки для полей HandBooks AdminViews
    HasOne(
            "user",                    # Точное имя атрибута relationship с back_populates
            identity="user",           # Идентификатор связанной модели в админке
            label="Пользователь",
        ),
    """

    def __init__(self, type: int = 0):
        """
        field
        hasone: список one-to-many fields
        """
        # локализованные поля ('name', 'description', ...)
        if type == 0:
            self.fields_localized: tuple = (
                settings.handbooks_fields
            )  # settings.FIELDS_LOCALIZED
        elif type == 1:
            self.fields_localized: tuple = settings.drink_fields
        # языковые суффиксы ('', '_ru', ...)
        self.langs: tuple = settings.lang_suffixes
        # поля типа  TextAreaField
        self.textareafields: tuple = ("description", "recommendation", "madeof")
        self.id = IntegerField("id", label="ID", exclude_from_create=True)
        self.created_at = DateTimeField(
            "created_at",
            label="Дата создания",
            exclude_from_list=True,
            exclude_from_create=True,
            exclude_from_edit=True,
            orderable=True,
        )
        self.update_at = DateTimeField(
            "created_at",
            label="Дата обновления",
            exclude_from_list=True,
            exclude_from_create=True,
            exclude_from_edit=True,
            orderable=True,
        )
        self.localized_fields = self.localized_field_generator()

    def localized_field_generator(self) -> list:
        """
        возвращает список локлизованных полей
        """
        strfields: list = []
        textfields: list = []
        for lang in self.langs:
            required = True if lang == "" else False
            for field in self.fields_localized:
                if field in self.textareafields:
                    textfields.append(
                        TextAreaField(
                            f"{field}{lang}",
                            label=f"{field}{lang}".capitalize(),
                            required=False,
                            exclude_from_list=True,
                            orderable=False,
                        )
                    )
                else:
                    strfields.append(
                        StringField(
                            f"{field}{lang}",
                            label=f"{field}{lang}".capitalize(),
                            required=required if field not in ["subtitle"] else False,
                            searchable=True,
                            orderable=True,
                        )
                    )
        result: list = strfields + textfields
        return result

    def __simple__(self):
        self.id = IntegerField("id", label="ID", exclude_from_create=True)

    def __call__(self, *args, **kwargs):
        result: list = [self.id]
        result.extend(self.localized_fields)
        result.append(self.created_at)
        result.append(self.update_at)
        return result


class HandBooksFieldsCoreFree(HandBooksFieldsCore):
    """
    для полей nullable true в моделях с составным индексом
    """

    def localized_field_generator(self) -> list:
        """
        возвращает список локлизованных полей
        """
        strfields: list = []
        textfields: list = []
        for lang in self.langs:
            # required = True if lang == '' else False
            for field in self.fields_localized:
                if field in self.textareafields:
                    textfields.append(
                        TextAreaField(
                            f"{field}{lang}",
                            label=f"{field}{lang}".capitalize(),
                            required=False,
                            exclude_from_list=True,
                            orderable=False,
                        )
                    )
                else:
                    strfields.append(
                        StringField(
                            f"{field}{lang}",
                            label=f"{field}{lang}".capitalize(),
                            required=False,
                            searchable=True,
                            orderable=True,
                        )
                    )
        result: list = strfields + textfields
        return result


class CleanColorField(ColorField):
    # 1. Привязываем шаблон для Detail страницы
    display_template = "displays/color.html"
    name = "color"
    label = "Цвет"
    help_text = "Цвет фона на изображении"


@dataclass
class ModelField:
    model_name: str


@dataclass
class ProtectedSeaweedImageField(ImageField):
    display_template: str = "displays/large_image.html"
    model: ModelType = None

    async def serialize_value(
        self, request: Request, value: Any, action: RequestAction
    ) -> Any:
        # Извлекаем оригинальный словарь starlette-admin с метаданными файла
        serialized = await super().serialize_value(request, value, action)
        # Если файл в базе есть и поле заполнено
        if serialized:
            if action == RequestAction.LIST:
                k = "thumbnail_url"
            else:
                k = "url"
            file_id = serialized.get(k).split("/")[-1]
            clean_url = request.url_for("admin:protected_media", filename=file_id)
            path = str(clean_url)
            content_type = serialized.get("content_type", "image/jpeg")
            clean_url = URL(path).include_query_params(content_type=content_type)
            serialized["url"] = str(clean_url)
            serialized.pop("thumbnail_url")
            return serialized
        return serialized

    """
    async def parse_form_data(self, request: Request,
                              form_data: FormData,
                              action: RequestAction) -> Tuple[Union[UploadFile, List[UploadFile], None], bool]:
        #    парсинг данных
        file, should_be_deleted = await super().parse_form_data(request, form_data, action)
        logger.info(f'{self.model.__name__=}')
        logger.info(f'{type(file)=}, {should_be_deleted=}, {self.id=}, {form_data.keys()}')
        logger.info(f'{form_data.get("drink")}')
        return file, should_be_deleted
    """
