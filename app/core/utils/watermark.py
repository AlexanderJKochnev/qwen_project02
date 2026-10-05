# app.core.utils.watermark.py
"""
watermark: добавляется к тексту ai generated
"""

from app.core.config.project_config import settings

STATUS_MARKERS = {
    "ai": settings.watermark,  # ai translated/generated
    "lemma": settings.watermark_lemma,  # Обработан (извлечены словарные пары)
    "error": settings.watermark_third,  # Ошибка (зарезервировано)
}

# Обратный словарь для быстрого поиска статуса по символу
MARKER_TO_STATUS = {v: k for k, v in STATUS_MARKERS.items()}
# ALL_MARKERS = list(STATUS_MARKERS.values())
MARKERS_STR = "".join(list(STATUS_MARKERS.values()))


def clear_wtm(txt: str) -> str:
    """удаляет все ватермарки"""
    return txt.rstrip(MARKERS_STR)


def add_wtm(txt: str, watermark: str = "ai") -> str:
    wtm = STATUS_MARKERS.get(watermark)
    return f'{txt.rstrip(MARKERS_STR)}{STATUS_MARKERS.get(wtm, "")}'


def del_wtm(txt: str, watermark: str = "ai") -> str:
    # return txt.removesuffix(wtm)  # этот метод more readable но медленее на 15%
    wtm = STATUS_MARKERS.get(watermark, "ABRA_CADA_BRA")
    return txt[:-1] if txt.endswith(wtm) else txt
