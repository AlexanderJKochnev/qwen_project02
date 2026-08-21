# app.core.admin.config.py
"""
starlette-admin
"""

import json

from fastapi import FastAPI
from jinja2 import ChoiceLoader, Environment, FileSystemLoader
from starlette.templating import Jinja2Templates
from starlette_admin import CustomView, RequestAction
from starlette_admin.contrib.sqla import Admin
from starlette_admin.helpers import get_file_icon
from starlette_admin.i18n import (
    get_locale,
    get_locale_display_name,
    get_timezone,
    get_timezone_display_name,
    gettext,
    I18nConfig,
    ngettext,
)
from starlette_admin.views import BaseModelView, DropDown, Link

from app.admin.auth import AdminAuthProvider
from app.admin.views import (
    AutoView,
    CategoryView,
    CountryView,
    DrinkFoodView,
    DrinkVarietalView,
    DrinkView,
    FoodView,
    HandbookView,
    ItemView,
    ParcelView,
    ProducerTitleView,
    ProducerView,
    PromptView,
    ProtectedSeaweedMediaView,
    RegionView,
    SiteView,
    SourceView,
    SubcategoryView,
    SubregionView,
    SuperFoodView,
    TranslateHelperView,
    UserAdminView,
    VarietalView,
)
from app.auth.models import User
from app.core.config.project_config import settings
from app.support import (
    BaseIngredient,
    Body,
    Category,
    Classification,
    Country,
    Designation,
    Drink,
    DrinkFood,
    DrinkVarietal,
    Food,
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
    TastingNote,
    Varietal,
    VintageConfig,
)
from app.support.ollama.model import ISOLanguage, Prompt, Proption, WriterRule
from app.support.vllm.model import TranslateHelper


class CustomAdmin(Admin):
    """
    переписываем def _setup_templates_ что бы не лез за дефолтными шаблонами
    """

    def __init__(self, *args, parent_app=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.parent_app = parent_app

    def _setup_templates(self) -> None:
        env = Environment(
            loader=ChoiceLoader(
                [
                    FileSystemLoader(self.templates_dir),
                    # PackageLoader("starlette_admin", "templates"),
                    # PrefixLoader(
                    #    {
                    #         "@starlette-admin": PackageLoader(
                    #             "starlette_admin", "templates"
                    #         ),
                    #     }
                    # ),
                ]
            ),
            extensions=["jinja2.ext.i18n"],
            autoescape=True,
        )
        templates = Jinja2Templates(env=env)

        # globals
        templates.env.globals["views"] = self._views
        templates.env.globals["app_title"] = self.title
        templates.env.globals["is_auth_enabled"] = self.auth_provider is not None
        templates.env.globals["__name__"] = self.route_name
        templates.env.globals["logo_url"] = self.logo_url
        templates.env.globals["login_logo_url"] = self.login_logo_url
        templates.env.globals["favicon_url"] = self.favicon_url
        templates.env.globals["custom_render_js"] = self.custom_render_js
        templates.env.globals["get_locale"] = get_locale
        templates.env.globals["get_locale_display_name"] = get_locale_display_name
        templates.env.globals["i18n_config"] = self.i18n_config or I18nConfig()
        templates.env.globals["get_timezone"] = get_timezone
        templates.env.globals["get_timezone_display_name"] = get_timezone_display_name
        templates.env.globals["timezone_config"] = self.timezone_config
        # filters
        templates.env.filters["is_custom_view"] = lambda r: isinstance(r, CustomView)
        templates.env.filters["is_link"] = lambda res: isinstance(res, Link)
        templates.env.filters["is_model"] = lambda res: isinstance(res, BaseModelView)
        templates.env.filters["is_dropdown"] = lambda res: isinstance(res, DropDown)
        templates.env.filters["get_admin_user"] = (
            self.auth_provider.get_admin_user if self.auth_provider else None
        )
        templates.env.filters["get_admin_config"] = (
            self.auth_provider.get_admin_config if self.auth_provider else None
        )
        templates.env.filters["tojson"] = lambda data: json.dumps(data, default=str)
        templates.env.filters["file_icon"] = get_file_icon
        templates.env.filters["to_model"] = self._find_model_from_identity
        templates.env.filters["is_iter"] = lambda v: isinstance(v, (list, tuple))
        templates.env.filters["is_str"] = lambda v: isinstance(v, str)
        templates.env.filters["is_dict"] = lambda v: isinstance(v, dict)
        templates.env.filters["ra"] = RequestAction
        # install i18n
        templates.env.install_gettext_callables(gettext, ngettext, True)  # type: ignore
        self.templates = templates


def setup_starlette_admin(app: FastAPI, async_engine) -> Admin:
    """Инициализирует админку, принимая асинхронный AsyncEngine."""
    categories = [
        CategoryView(Category, identity="category", label="Категории", parent_app=app),
        SubcategoryView(
            Subcategory, identity="subcategory", label="Подкатегории", parent_app=app
        ),
    ]
    geography = [
        CountryView(Country, identity="country", label="Страны", parent_app=app),
        RegionView(Region, identity="region", label="Регионы", parent_app=app),
        SubregionView(
            Subregion, identity="subregion", label="Cубрегионы", parent_app=app
        ),
        SiteView(Site, identity="site", label="Терруары", parent_app=app),
        ParcelView(Parcel, identity="parcel", label="Миктротерруары", parent_app=app),
    ]
    pairing = [
        VarietalView(
            Varietal, identity="varietal", label="Сорта винограда", parent_app=app
        ),
        SuperFoodView(
            Superfood, identity="superfood", label="Тип продуктов", parent_app=app
        ),
        FoodView(Food, identity="food", label="Продукты", parent_app=app),
        DrinkVarietalView(
            DrinkVarietal,
            identity="drink_varietal",
            label="Сорта винограда, входящие в состав",
            parent_app=app,
        ),
        DrinkFoodView(
            DrinkFood,
            identity="drink_food",
            label="Сочетание с продуктами",
            parent_app=app,
        ),
    ]
    producer = [
        ProducerTitleView(
            ProducerTitle,
            identity="producertitle",
            label="Тип производителя",
            parent_app=app,
        ),
        ProducerView(
            Producer, identity="producer", label="Производитель", parent_app=app
        ),
    ]
    other = [
        HandbookView(
            BaseIngredient,
            identity="baseingredient",
            label="Основные ингредиенты",
            parent_app=app,
        ),
        HandbookView(Body, identity="body", label="Тело вина", parent_app=app),
        HandbookView(Glassware, identity="glassware", label="Бокалы", parent_app=app),
        HandbookView(Scale, identity="scale", label="Scale", parent_app=app),
        HandbookView(
            TastingNote,
            identity="tastingnote",
            label="Вкусовые оттенки",
            parent_app=app,
        ),
        HandbookView(
            Classification,
            identity="classification",
            label="Classification",
            parent_app=app,
        ),
        HandbookView(
            Designation, identity="designation", label="Designation", parent_app=app
        ),
        HandbookView(
            VintageConfig,
            identity="vintageconfig",
            label="VintageConfig",
            parent_app=app,
        ),
    ]
    translate = [
        TranslateHelperView(
            TranslateHelper,
            identity="translatehelper",
            label="Словарь сложных терминов",
            parent_app=app,
        ),
        AutoView(ISOLanguage, identity="isolanguage", label="Языки", parent_app=app),
        PromptView(
            Prompt, identity="prompt", label="Роли (system prompt)", parent_app=app
        ),
        AutoView(
            WriterRule,
            identity="writerrule",
            label="Правила перевода (User prompt)",
            parent_app=app,
        ),
        AutoView(Proption, identity="proption", label="Настройки LLM", parent_app=app),
    ]
    admin = CustomAdmin(
        engine=async_engine,  # Передаем ваш асинхронный engine
        title="Админ панель",
        base_url="/panel",
        templates_dir="templates",  # Указывает на вашу папку с измененным layout.html
        statics_dir="statics",  # Указывает на папку со скачанными CSS/JS файлами
        auth_provider=AdminAuthProvider(),
        route_name="admin",
        parent_app=app,
    )

    # admin.add_view(
    #     UserAdminView(User, identity="user", label="Пользователи", parent_app=app)
    # )
    # admin.add_view(SomeView(TranslateHelper, identity="translatehelper", label="Словарь"))
    admin.add_view(
        SourceView(Source, identity="source", label="Источники данных", parent_app=app)
    )
    admin.add_view(
        DropDown("Categories", icon="fa fa-list", always_open=False, views=categories)
    )
    admin.add_view(
        DropDown("Geography", icon="fa fa-list", always_open=False, views=geography)
    )
    admin.add_view(
        DropDown(
            "Varietals & pairing", icon="fa fa-list", always_open=False, views=pairing
        )
    )
    admin.add_view(
        DropDown(
            "Wineries & Distilleries",
            icon="fa fa-list",
            always_open=False,
            views=producer,
        )
    )
    admin.add_view(DropDown("Other", icon="fa fa-list", always_open=False, views=other))
    admin.add_view(
        DropDown(
            "Translate services", icon="fa fa-list", always_open=False, views=translate
        )
    )
    # Other
    admin.add_view(
        ProtectedSeaweedMediaView(
            seaweed_base_url=settings.seaweed_url, label="seaweed_img"
        )
    )
    admin.add_view(DrinkView(Drink, identity="drink", label="Drink", parent_app=app))
    admin.add_view(ItemView(Item, identity="item", label="Item", parent_app=app))

    admin.mount_to(app)

    return admin
