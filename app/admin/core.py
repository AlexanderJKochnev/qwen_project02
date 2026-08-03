# app.admin.core.py
"""
core component of views
"""
from dataclasses import dataclass
from typing import Any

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
class ProtectedSeaweedImageField(ImageField):
    async def serialize_value(
            self, request: Request, value: Any, action: RequestAction
    ) -> Any:
        # Извлекаем оригинальный словарь starlette-admin с метаданными файла
        serialized = await super().serialize_value(request, value, action)

        if serialized and "url" in serialized:
            filename = serialized.get("filename")
            content_type = serialized.get("content_type", "image/jpeg")

            # Извлекаем корень админки из текущего URL (например, из '/admin/product/list' получим '/admin')
            # Находим первое вхождение пути, если админка имеет кастомный префикс
            current_path = request.url.path

            # По умолчанию ищем стандартный префикс. Если у вас в Admin(base_url="/something"), замените "admin" на него
            admin_prefix = "admin"

            # Безопасно отрезаем всё, что идет после префикса админки
            if f"/{admin_prefix}" in current_path:
                base_parts = current_path.split(f"/{admin_prefix}")
                admin_base_path = f"{base_parts[0]}/{admin_prefix}".rstrip("/")
            else:
                admin_base_path = "/admin"  # Дефолтный фолбек

            # Формируем путь до нашего CustomView
            protected_path = f"{admin_base_path}/protected-seaweed-media/{filename}"

            # Используем родной класс URL из Starlette для добавления query_params
            clean_url = URL(protected_path).include_query_params(content_type=content_type)

            # Передаем готовую строку во фронтенд
            serialized["url"] = str(clean_url)

        return serialized
