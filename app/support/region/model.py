# app/support/region/model.py
from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import (Mapped, mapped_column, relationship)
from starlette.requests import Request

from app.core.config.project_config import settings
from app.core.models.base_model import BaseFullFree, plural, str_null_false
from app.service_registry import registers_search_update

if TYPE_CHECKING:
    from app.support.country.model import Country


@registers_search_update("subregion.site.drink.item")
class Region(BaseFullFree):
    table_description = ('географические указания, аппелласьоны и регионы происхождения '
                         'в рамках международных классификаторов алкогольной и безалкогольной индустрии')
    lazy = settings.LAZY
    cascade = settings.CASCADE
    single = 'region'
    plural_name = plural(single)
    name: Mapped[str_null_false]
    country_id: Mapped[int] = mapped_column(ForeignKey("countries.id"), nullable=False, index=True)
    country: Mapped["Country"] = relationship(back_populates=plural_name, lazy=lazy)

    subregions = relationship("Subregion", back_populates=single,
                              cascade=cascade,
                              lazy=lazy)
    __composite_fk_field__ = 'country_id'
    """
    __table_args__ = (
        Index("uq_  name_country_unique", "name", "country_id", unique=True,
              postgresql_nulls_not_distinct=True  # Ключевой параметр
              ),
    )
    """

    @property
    def full_name(self) -> str:
        """
        Формирует полное имя: 'Subregion, Region, Country'
        """
        parts = []

        # Безопасно собираем географическую цепочку снизу вверх
        if self.country:
            parts.append(self.country.name)

        geo_string = ", ".join([p for p in parts if p])

        if self.name and len(self.name.strip()) > 0:
            return f"{self.name} ({geo_string})" if geo_string else self.name

        return geo_string or "Без названия"

    def __admin_select2_repr__(self, request: Request) -> str:
        return f'<div>{escape(self.full_name)}</div>'

    async def __admin_repr__(self, request):
        """
        используется в starlette-admin
        костыль, но другого пока нет
        remove Other
        remove double
        """
        session: AsyncSession = request.state.session
        from app.support.country.model import Country
        query = select(Country.name).where(Country.id == self.country_id)
        result = await session.execute(query)
        country = result.scalar_one_or_none()
        return self.good_view(country, self.name)

    def good_view(self, name: str | None, subname: str | None):
        """
            преобразование для вывода на экран
        """
        if not subname or len(subname) == 0:
            return name.capitalize() or "Без категории"
        return f'{subname.capitalize()} ({name.capitalize()})'