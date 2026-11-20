# app/support/Item/model.py

from __future__ import annotations
from typing import TYPE_CHECKING
from sqlalchemy import ForeignKey, Index, select, Text, text, UniqueConstraint
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.dialects.postgresql import CHAR

# from sqlalchemy.engine import Connection
# from sqlalchemy.sql import Table

from app.core.models.base_model import Base, BaseAt, ion, money, volume
from app.core.models.image_mixin import ImageMixin
from app.core.models.mixins import Search

if TYPE_CHECKING:
    from app.support.drink.model import Drink


class Item(Base, BaseAt, ImageMixin):
    vol: Mapped[volume]  # объем тары
    price: Mapped[money]  # цена
    count: Mapped[ion]  # количество

    drink_id: Mapped[int] = mapped_column(
        ForeignKey("drinks.id"), nullable=False, index=True
    )
    drink: Mapped["Drink"] = relationship(back_populates="items")

    # search_content: Mapped[str] = mapped_column(Text, deferred=True, nullable=True)
    # vector_status: Mapped[str] = mapped_column(CHAR, nullable=True, default="p")

    __table_args__ = (
        UniqueConstraint("vol", "drink_id", name="uq_items_unique"),
        Index(
            "uq_unique",
            "drink_id",
            "vol",
            "price",
            "count",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        """
        Index(
            "idx_p_name",
            "vector_status",
            postgresql_where=text("vector_status = 'p'"),
        ),
        # Индекс для синхронизатора, который ищет готовые векторы для отправки в ClickHouse
        Index(
            "idx_c_name",
            "vector_status",
            postgresql_where=text("vector_status = 'c'"),
        ),
        """,
    )

    """
    _local_table_args = (
        UniqueConstraint("vol", "drink_id", name="uq_items_unique"),
        Index(
            "uq_unique",
            "drink_id",
            "vol",
            "price",
            "count",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )
    """

    def __str__(self):
        # переоопределять в особенных формах
        # return f'{self.drink.__str__()}, {self.vol / 100:.2%} %'
        return (
            f"{self.drink}, {f'{self.vol / 100:.2%}' if self.vol is not None else ''}"
        )
        # f"{number/100:.2%} " (54.34% = 0.5434)

    def __repr__(self):
        # return f"<Category(name={self.name})>"
        return str(self)

    async def __admin_repr__(self, request):
        """
        используется в starlette-admin
        костыль, но другого пока нет
        remove Other
        remove double
        """
        session: AsyncSession = request.state.session
        from app.support import Drink

        query = select(Drink.display_name, Drink.title, Drink.subtitle).where(
            Drink.id == self.drink_id
        )
        result = await session.execute(query)
        row = result.first()
        drink = row[0] or f"{row[1], row[2]}".replace("None", "")
        result = f"{drink}, {self.vol} l"
        return result.replace("None", "")
