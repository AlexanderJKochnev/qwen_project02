# app.core.models.vector_tmp.py
from sqlalchemy import event, Index, Integer, LargeBinary, PrimaryKeyConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models.base_model import Base


class Vector_tmp(Base):
    __tablename__ = "vector_tmp"
    # подтянется id из base - это не счетчик а tbl.id
    id: Mapped[int] = mapped_column(
        Integer, nullable=False
    )  # , primary_key=True, autoincrement=False)
    tbl: Mapped[str] = mapped_column(String, nullable=False)  # , primary_key=True)
    vector: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    __table_args__ = (
        # индекс для Фазы 3: «забрать всё, что готово к отправке»
        # (если у вас vector_tmp действительно хранит ТОЛЬКО готовые — индекс не нужен,
        #  но он дешёвый и полезен, если планируете статусы внутри)
        PrimaryKeyConstraint("id", "tbl", name="vector_tmp_pkey"),
        Index("idx_vector_tmp_tbl", "tbl"),
    )


@event.listens_for(Vector_tmp.__table__, "after_create")
def set_storage_external(target, connection, **kw):
    # скорее всего не сработает - выполнить в psql вручную
    connection.execute(
        f"ALTER TABLE {target.name} ALTER COLUMN vector SET STORAGE EXTERNAL;"
    )
