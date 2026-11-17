# app.core.utils.pretty_loguru.py
from rich.pretty import pretty_repr
from loguru import logger

"""
красивый логгер для loguru
logger.pretty(payload)
logger.pretty(payload, title="Входящий вебхук:", level="INFO")
logger.pretty([1, 2, 3, {"a": 1}], expand_all=False)

"""


def pretty_log(data, title: str = "", level: str = "DEBUG", expand_all: bool = True):
    formatted = pretty_repr(data, expand_all=expand_all, indent_size=4)
    message = f"{title}\n{formatted}" if title else f"\n{formatted}"
    logger.opt(depth=1).log(level, message)
