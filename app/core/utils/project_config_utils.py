# app.core.utils.project_config.utils.py
"""
утилиты использующие project_config
"""

from app.core.config.project_config import settings


def tbl_name(model) -> str:
    """
    имя таблицы в clickhouse в которой хранится индекс для таблицы postgresql
    """
    return f"{model.__name__.lower()}_{settings.COMPOSE_PROJECT_NAME}_inverted_index"
