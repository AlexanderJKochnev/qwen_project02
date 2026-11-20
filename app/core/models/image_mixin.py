# app/core/models/image_mixin.py
from starlette.datastructures import UploadFile
from sqlalchemy import String
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import ARRAY
from typing import Optional, TYPE_CHECKING

from app.core.config.project_config import settings

if TYPE_CHECKING:
    from app.core.models.base_model import Base  # noqa: F401


class ImageMixin:
    """Mixin для добавления функционала изображений к моделям"""

    # deprecated image file name (оставлено для обратной совместимости - потом удалить
    # image_path: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # deprecatede image id - ИМЯ НЕ МЕНЯТЬ
    # image_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # ПРЕДЫДУЩИЕ ЗНАЧЕНИЯ DEPRECATED удалить после импорта данных в seaweeds
    # это имя сохранено в переменных - его не менять
    seaweed_fids: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=True)
    # ДАННЫЕ В ЭТОМ ПОЛЕЯ ХРАНЯТСЯ СЛЕДУЮЩИМ СПОСОБОМ:
    # кол-во не огранично НО ОСНОВНЫМИ СЧИТАЮТСЯ 0 И 1
    # каждый элемент это fid файла в seaweed
    # 0,2,4,6, ... полные изображения
    # 1,3,5,7, ... их thumbnail
    # default image seaweed_fids_default

    @hybrid_property
    def admin_image_00(self) -> dict | None:
        """
        ЧТЕНИЕ: Это свойство возвращает ГОТОВУЮ структуру, которую
        коробочный ImageField из starlette-admin понимает без кастомизации.
        суффик - индекс fid в seaweed_fids (0, 2, 4, ...)
        """
        IMAGE_BASE_URL = settings.VITE_API_URL
        if not self.seaweed_fids or len(self.seaweed_fids) < 1:
            return None
        full_id = self.seaweed_fids[0]
        thumb_id = self.seaweed_fids[1] if len(self.seaweed_fids) > 1 else full_id

        return {
            "filename": f"image_{full_id}.jpeg",
            "content_type": "image/jpeg",
            "url": f"{IMAGE_BASE_URL}/seaweeds/direct/{full_id}",
            "thumbnail_url": f"{IMAGE_BASE_URL}/seaweeds/direct/{thumb_id}",
        }

    @hybrid_property
    def admin_image_02(self) -> dict | None:
        """
        ЧТЕНИЕ: Это свойство возвращает ГОТОВУЮ структуру, которую
        коробочный ImageField из starlette-admin понимает без кастомизации.
        """
        IMAGE_BASE_URL = settings.VITE_API_URL
        if not self.seaweed_fids or len(self.seaweed_fids) < 3:
            return None
        full_id = self.seaweed_fids[2]
        thumb_id = self.seaweed_fids[3] if len(self.seaweed_fids) > 3 else full_id
        return {
            "filename": f"image_{full_id}.jpeg",
            "content_type": "image/jpeg",
            "url": f"{IMAGE_BASE_URL}/seaweeds/direct/{full_id}",
            "thumbnail_url": f"{IMAGE_BASE_URL}/seaweeds/direct/{thumb_id}",
        }
