# app.core.models.vector_tmp.py
from sqlalchemy import (
    BigInteger,
    CHAR,
    event,
    Float,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models.base_model import Base


class Vector_tmp(Base):
    __tablename__ = "vector_tmp"
    # id записи
    id: Mapped[int] = mapped_column(Integer, nullable=False)
    # имя таблицы (если в дальнейшем будет индексироваться не только items
    tbl: Mapped[str] = mapped_column(String, nullable=False)
    # текстовые данные
    search_source: Mapped[str] = mapped_column(Text, deferred=True, nullable=True)
    # векторные данные - см. vector_sparse_tmp
    # sparse_vec: Mapped[dict[str, float]] = mapped_column(JSONB, nullable=True)
    # статус:
    vector_status: Mapped[str] = mapped_column(CHAR, nullable=True, default="p")

    __table_args__ = (
        PrimaryKeyConstraint("id", "tbl", name="vector_tmp_pkey"),
        Index("idx_vector_tmp_tbl", "tbl"),
        Index(
            "idx_vector_tmp_pending",
            "tbl",
            "id",
            postgresql_where=text("search_source IS NULL"),
        ),
    )


class VectorSparseTmp(Base):
    __tablename__ = "vector_sparse_tmp"

    # Составной первичный ключ: для одного item_id токены уникальны
    # Для удаленного документа: token = '', weight = 0.0
    tbl: Mapped[str] = mapped_column(String(64), primary_key=True)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token: Mapped[str] = mapped_column(String(128), primary_key=True, default="")
    weight: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    __table_args__ = (Index("ix_vector_sparse_tmp_tbl", "tbl"),)


"""
ЭТУ НАСТРОЙКУ ЛУЧШЕ ВСЕГО ВКЛЮЧАТЬ ДЛЯ dense vector (LargeBinary) - для разреженного только повредит
КРОМЕ ТОГО ВКЛЮЧАТЬ ЛУЧШЕ ЧЕРЕЗ МАКРОС В  lifespan (подключение расширений)
@event.listens_for(Vector_tmp.__table__, "after_create")
def set_storage_external(target, connection, **kw):
    # скорее всего не сработает - выполнить в psql вручную
    connection.execute(
        f"ALTER TABLE {target.name} ALTER COLUMN vector SET STORAGE EXTERNAL;"
    )
"""
