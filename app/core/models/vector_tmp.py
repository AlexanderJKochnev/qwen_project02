# app.core.models.vector_tmp.py
from sqlalchemy import event, Index, Integer, LargeBinary, String
from sqlalchemy.ext.asyncio import AsyncAttrs
from sqlalchemy.orm import DeclarativeBase, declared_attr, Mapped, mapped_column


class Base(AsyncAttrs, DeclarativeBase):
    __abstract__ = True
    pass


class Vector_tmp(Base):
    __tablename__ = "vector_tmp"

    product_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tbl: Mapped[str] = mapped_column(String, primary_key=True)
    vector: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    __table_args__ = (
        # индекс для Фазы 3: «забрать всё, что готово к отправке»
        # (если у вас vector_tmp действительно хранит ТОЛЬКО готовые — индекс не нужен,
        #  но он дешёвый и полезен, если планируете статусы внутри)
        Index("idx_vector_tmp_tbl", "tbl"),
    )


@event.listens_for(Vector_tmp.__table__, "after_create")
def set_storage_external(target, connection, **kw):
    connection.execute(
        f"ALTER TABLE {target.name} ALTER COLUMN vector SET STORAGE EXTERNAL;"
    )
