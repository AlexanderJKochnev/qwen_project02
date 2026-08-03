# app.admin.core.py
"""
core component of views
"""
import urllib
from dataclasses import dataclass
from typing import Any

from markupsafe import Markup
from starlette.requests import Request
from starlette_admin import BaseField, ColorField, DateTimeField, IntegerField, RequestAction, StringField, \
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


class SeaweedImageField(BaseField):
    """Кастомное поле для отображения изображений из массива seaweed_fids."""

    async def render_list(self, request: Request, value: list[str]) -> str:
        """Отображение миниатюры (thumbnail) в таблице списка."""
        if not value or len(value) < 2:
            return Markup("<em>Нет фото</em>")

        # Индекс 1 — это thumbnail
        thumb_id = value[1]
        url = f"{IMAGE_BASE_URL}/seaweeds/direct/{thumb_id}"

        return Markup(
            f'<img src="{url}" style="max-height: 50px; max-width: 50px; object-fit: cover; border-radius: 4px;">'
        )

    async def render_details(self, request: Request, value: list[str]) -> str:
        """Отображение полного изображения на странице просмотра (Read)."""
        if not value or len(value) < 1:
            return Markup("<em>Нет фото</em>")

        # Индекс 0 — это целое изображение
        full_id = value[0]
        url = f"{IMAGE_BASE_URL}/seaweeds/direct/{full_id}"

        return Markup(
            f'<a href="{url}" target="_blank">'
            f'<img src="{url}" style="max-height: 300px; max-width: 100%; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1);">'
            f'</a>'
        )

    async def render_form(self, request: Request, value: list[str]) -> str:
        """Отображение превью полного изображения на странице редактирования (Edit)."""
        # Рендерим дефолтное поле (по умолчанию BaseField рендерит текстовый инпут)
        form_input = await super().render_form(request, value)

        if not value or len(value) < 1:
            return form_input

        # Индекс 0 — целое изображение
        full_id = value[0]
        url = f"{IMAGE_BASE_URL}/seaweeds/direct/{full_id}"

        preview_html = (f'<div style="margin-top: 10px;">'
                        f'<p><small style="color: #6c757d;">Текущее изображение (оригинал):</small></p>'
                        f'<img src="{url}" style="max-height: 150px; border-radius: 4px; border: 1px solid #dee2e6;">'
                        f'</div>')

        return Markup(f"{form_input}{preview_html}")


@dataclass
class ProxyImageField(BaseField):
    """
    Кастомное поле, которое генерирует URL к прокси-эндпоинту
    вместо прямого URL защищенного ресурса.
    """
    async def serialize_value(
        self, request: Request, value: Any, action: RequestAction
    ) -> dict:
        if not value:
            return {}

        # Извлекаем URL. Поле 'thumbnail_url' для миниатюр, 'url' для полного размера.
        image_url = value.get("thumbnail_url") or value.get("url")
        if not image_url:
            return {}

        # Кодируем URL и формируем путь к нашему прокси-эндпоинту
        encoded_url = urllib.parse.quote(image_url, safe="")
        proxy_path = f"/admin/image-proxy?url={encoded_url}"

        # Возвращаем словарь с 'url', который является путем к прокси.
        # На основании этого 'url' starlette-admin сгенерирует тег <img>.
        return {"url": proxy_path}
