# app.core.utils.watermark.py
"""
watermark: добавляется к тексту ai generated
"""

from app.core.config.project_config import settings

STATUS_MARKERS = {
    "ai": settings.watermark,  # ai translated/generated
    "lemma": settings.watermark_lemma,  # Обработан (извлечены словарные пары)
    "error": settings.watermark_third,  # Ошибка (зарезервировано
}

watermark = settings.watermark


def add_wtm(txt: str, watermark: str = "ai") -> str:
    wtm = STATUS_MARKERS.get(watermark)
    if wtm:
        return f"{txt}{wtm}"
    else:
        return txt


def del_wtm(txt: str, watermark: str = "ai") -> str:
    # return txt.removesuffix(wtm)  # этот метод more readable но медленее на 15%
    wtm = STATUS_MARKERS.get(watermark, "ABRA_CADA_BRA")
    return txt[:-1] if txt.endswith(wtm) else txt
