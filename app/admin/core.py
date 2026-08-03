# app.admin.core.py
"""
core component of views
"""
from dataclasses import dataclass
from typing import Any
from loguru import logger
from starlette.datastructures import URL
from starlette.requests import Request
from starlette_admin import ColorField, DateTimeField, ImageField, IntegerField, RequestAction, StringField, \
    TextAreaField

from app.core.config.project_config import settings

IMAGE_BASE_URL = settings.VITE_API_URL


class HandBooksFieldsCore():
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
            self.fields_localized: tuple = settings.handbooks_fields  # settings.FIELDS_LOCALIZED
        elif type == 1:
            self.fields_localized: tuple = settings.drink_fields
        # языковые суффиксы ('', '_ru', ...)
        self.langs: tuple = settings.lang_suffixes
        # поля типа  TextAreaField
        self.textareafields: tuple = ('description', 'recommendation', 'madeof')
        self.id = IntegerField("id", label="ID", exclude_from_create=True)
        self.created_at = DateTimeField("created_at", label="Дата создания", exclude_from_list=True,
                                        exclude_from_create=True, exclude_from_edit=True,
                                        orderable=True)
        self.update_at = DateTimeField(
            "created_at", label="Дата обновления", exclude_from_list=True, exclude_from_create=True,
            exclude_from_edit=True, orderable=True
        )
        self.localized_fields = self.localized_field_generator()

    def localized_field_generator(self) -> list:
        """
            возвращает список локлизованных полей
        """
        strfields: list = []
        textfields: list = []
        for lang in self.langs:
            required = True if lang == '' else False
            for field in self.fields_localized:
                if field in self.textareafields:
                    textfields.append(TextAreaField(f'{field}{lang}', label=f'{field}{lang}'.capitalize(),
                                                    required=False, exclude_from_list=True, orderable=False))
                else:
                    strfields.append(StringField(f'{field}{lang}', label=f'{field}{lang}'.capitalize(),
                                                 required=required, searchable=True, orderable=True,
                                                 ))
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


class CleanColorField(ColorField):
    # 1. Привязываем шаблон для Detail страницы
    display_template = "displays/color.html"
    name = 'color'
    label = 'Цвет'
    help_text = 'Цвет фона на изображении'


@dataclass
class ProtectedSeaweedImageField0(ImageField):
    async def serialize_value(
            self, request: Request, value: Any, action: RequestAction
    ) -> Any:
        # Извлекаем оригинальный словарь starlette-admin с метаданными файла
        serialized = await super().serialize_value(request, value, action)
        # Если файл в базе есть и поле заполнено
        if serialized:
            if action == RequestAction.LIST:
                k = 'thumbnail_url'
            else:
                k = 'url'
            file_id = serialized.get(k).split('/')[-1]
            clean_url = request.url_for("admin:protected_media", filename = file_id)
            path = str(clean_url)
            content_type = serialized.get("content_type", "image/jpeg")
            clean_url = URL(path).include_query_params(content_type = content_type)
            serialized['url'] = str(clean_url)
            serialized.pop['thumbnail_url']
            return serialized

            # admin_base_path = request.scope.get("root_path", "/admin").rstrip("/")
            # logger.warning(f'2.{admin_base_path=}')
            for k in ('url', 'thumbnail_url'):
                if k in serialized:
                    file_id = serialized.get(k).split('/')[-1]
                    clean_thumb_url = request.url_for("admin:protected_media", filename=file_id)
                    path = str(clean_thumb_url)
                    content_type = serialized.get("content_type", "image/jpeg")
                    clean_url = URL(path).include_query_params(content_type=content_type)
                    serialized[k] = str(clean_url)
        return serialized


@dataclass
class ProtectedSeaweedImageField(ImageField):
    async def serialize_value(
        self, request: Request, value: Any, action: RequestAction
    ) -> Any:
        serialized = await super().serialize_value(request, value, action)
        logger.warning(f'0.{serialized=}')
        if not serialized:
            return None

        # Имя глобального роута, который мы зарегистрируем в приложении ниже
        global_route_name = "seaweeds"

        # 1. Обрабатываем URL оригинала
        if "url" in serialized and serialized["url"]:
            file_fid = serialized["url"].split("/")[-1]  # Вытаскиваем FID
            # Нативно генерирует абсолютную ссылку с http://
            serialized["url"] = str(request.url_for(global_route_name, fid=file_fid))

        # 2. Обрабатываем URL миниатюры (thumbnail_url)
        if "thumbnail_url" in serialized and serialized["thumbnail_url"]:
            thumb_fid = serialized["thumbnail_url"].split("/")[-1]
            serialized["thumbnail_url"] = str(request.url_for(global_route_name, fid=thumb_fid))
        logger.warning(serialized)
        return serialized
