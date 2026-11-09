# app/core/config/database/db_config.py

from typing import Optional
from pydantic import PostgresDsn
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.core.config.project_config import get_path_to_root

# load_dotenv() - не использовать - путает


class ConfigDataBase(BaseSettings):
    """Postgresql Database Setting"""

    model_config = SettingsConfigDict(
        env_file=get_path_to_root(), env_file_encoding="utf-8", extra="ignore"
    )

    POSTGRES_USER: str
    POSTGRES_PASSWORD: str
    POSTGRES_HOST: str
    POSTGRES_PORT: str
    PGBOUNCER_PORT: str
    POSTGRES_DB: str
    DB_ECHO_LOG: bool
    PGBOUNCER_CONTAINER_NAME: str
    # probable secirity issue:
    SECRET_KEY: str
    ALGORITHM: str
    # НАСТРОЙКИ СОЕДИНЕНИЯ
    POOL_SIZE: int = 5
    MAX_OVERFLOW: int = 10
    DRIVER: str = "psycopg_async"  # asyncpg
    # закрывает зависшие соединения
    POOL_RECYCLE: int = 3600
    OLLAMA_HOST: str = "http://localhost:11434"
    OLLAMA_TIMEOUT: float = 60.0

    @property
    def database_url(self) -> str:  # Optional[PostgresDsn]:
        """
        выводит строку подключения
        :return:
        :rtype:
        """
        return (
            f"postgresql+{self.DRIVER}://{self.POSTGRES_USER}:"
            f"{self.POSTGRES_PASSWORD}@{self.PGBOUNCER_CONTAINER_NAME}:"
            f"{self.PGBOUNCER_PORT}/{self.POSTGRES_DB}"
        )
        """
        return (
            f"postgresql+{self.DRIVER}://{self.POSTGRES_USER}:"
            f"{self.POSTGRES_PASSWORD}@{self.POSTGRES_HOST}:"
            f"{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )
        """

    @property
    def django_database_url(self) -> str:  # Optional[PostgresDsn]:
        """
        выводит синхронную строку подключения
        :return:
        :rtype:
        """
        return (
            f"postgresql://{self.POSTGRES_USER}:"
            f"{self.POSTGRES_PASSWORD}@{self.PGBOUNCER_CONTAINER_NAME}:"
            f"{self.PGBOUNCER_PORT}/{self.POSTGRES_DB}"
        )

    @property
    def listener_database_url(self) -> str:  # Optional[PostgresDsn]:
        """
        выводит синхронную строку подключения
        :return:
        :rtype:
        """
        return (
            f"postgresql://{self.POSTGRES_USER}:"
            f"{self.POSTGRES_PASSWORD}@{self.POSTGRES_HOST}:"
            f"{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )


"""
        return (
            f"postgresql://{self.POSTGRES_USER}:"
            f"{self.POSTGRES_PASSWORD}@{self.POSTGRES_HOST}:"
            f"{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )
"""

settings_db = ConfigDataBase()


def get_auth_data():
    return {"secret_key": settings_db.SECRET_KEY, "algorithm": settings_db.ALGORITHM}
