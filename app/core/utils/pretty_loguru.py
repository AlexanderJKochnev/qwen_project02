# app.core.utils.pretty_loguru.py
from rich.pretty import pretty_repr

"""
красивый логгер для loguru
logger.pretty(payload)
logger.pretty(payload, title="Входящий вебхук:", level="INFO")
logger.pretty([1, 2, 3, {"a": 1}], expand_all=False)

"""


def pretty_log(data, title: str = "", level: str = "DEBUG", expand_all: bool = True):
    """Форматирует словари, списки и любые объекты с сохранением места вызова."""
    formatted = pretty_repr(data, indent_guides=True, expand_all=expand_all)
    message = f"{title}\n{formatted}" if title else f"\n{formatted}"

    # depth=1 заставляет loguru указывать на строку, откуда вызвали logger.pretty(),
    # а не на строку внутри этой функции
    logger.opt(depth=1).log(level, message)
