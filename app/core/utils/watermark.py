# app.core.utils.watermark.py
"""
watermark: добавляется к тексту ai generated
"""

from app.core.config.project_config import settings

watermark = settings.watermark


def add_wtm(txt: str) -> str:
    return f"{txt}{watermark}"


def del_wtm(txt: str, wtm: str = watermark) -> str:
    # return txt.removesuffix(wtm)  # этот метод more readable но медленее на 15%
    return txt[:-1] if txt.endswith(wtm) else txt
