# app/support/subregion/model.py
from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey
from sqlalchemy.orm import (Mapped, mapped_column, relationship)
from starlette.requests import Request

from app.core.config.project_config import settings
from app.core.models.base_model import BaseFullFree, plural
from app.service_registry import registers_search_update

if TYPE_CHECKING:
    from app.support.country.model import Region


@registers_search_update("site.drink.item")
class Subregion(BaseFullFree):
    table_description = ('географические указания, '
                         'аппелласьоны и регионы происхождения в рамках международных классификаторов '
                         'алкогольной и безалкогольной индустрии')
    lazy = settings.LAZY
    cascade = settings.CASCADE
    single_name = 'subregion'
    plural_name = plural(single_name)
    region_id: Mapped[int] = mapped_column(ForeignKey("regions.id"), nullable=False, index=True)
    region: Mapped["Region"] = relationship(back_populates=plural_name, lazy=lazy)

    sites = relationship("Site", back_populates=single_name, cascade=cascade, lazy=lazy)
    __composite_fk_field__ = 'region_id'
    """
    __table_args__ = (Index(
        "uq_  name_region_unique", "name", "region_id", unique=True, postgresql_nulls_not_distinct=True
        # Ключевой параметр
    ),)
    """

    @property
    def full_name(self) -> str:
        """
        Формирует полное имя: 'Subregion, Region, Country'
        """
        parts = []

        # Безопасно собираем географическую цепочку снизу вверх
        if self.region:
            parts.append(self.region.name)
            if self.region.country:
                parts.append(self.region.country.name)

        geo_string = ", ".join([p for p in parts if p])

        if self.name and len(self.name.strip()) > 0:
            return f"{self.name} ({geo_string})" if geo_string else self.name

        return geo_string or "Без названия"

    def __admin_select2_repr__(self, request: Request) -> str:
        return f'<div>{escape(self.full_name)}</div>'

    async def __admin_repr1__(self, request):
        """
        используется в starlette-admin
        """
        return self.full_name
        # return self.admin_image
