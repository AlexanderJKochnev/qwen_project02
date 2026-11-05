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
    vector: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    tbl: Mapped[str] = mapped_column(
        String, nullable=False, index=True
    )  # имена таблиц неуникальный индекс
    __table_args__ = (
        # Индекс только для строк, готовых к отправке в ClickHouse
        Index(
            "idx_vectors_ready_to_sync",
            "vector_status",
            postgresql_where=("vector_status = 'p'"),
        ),
        # Опционально: индекс для воркера, который ищет новые задачи
        Index(
            "idx_vectors_pending_task",
            "vector_status",
            postgresql_where=("vector_status = 'c'"),
        ),
    )


@event.listens_for(Vector_tmp.__table__, "after_create")
def set_storage_external(target, connection, **kw):
    connection.execute(
        f"ALTER TABLE {target.name} ALTER COLUMN vector SET STORAGE EXTERNAL;"
    )
