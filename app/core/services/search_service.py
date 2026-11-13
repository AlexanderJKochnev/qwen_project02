# app.core.service.search_service.py
"""
базовый класс для полнотекстового поиска
"""

from typing import NamedTuple, Optional, Type

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.database.click_async import ch_manager
from app.core.config.project_config import settings

# Корректные импорты репозиториев и утилит
from app.core.repositories.clickhouse_repository import ClickHouseRepositoryFactory
from app.core.repositories.search_repository import SearchCHRepository, SearchRepository
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.types import ModelType
from app.core.utils.fts_tokenizer import tokenized_string

# Импортируем наш универсальный синглтон ClickHouse, развернутый в on_startup воркера/FastAPI


class CleanedSearchQuery(NamedTuple):
    scenario: int
    fts_query: Optional[str] = None
    like_term: Optional[str] = None
    cursor: Optional[int] = None


class SearchService:
    """Класс для полнотекстового поиска (PostgreSQL FTS)"""

    # Предотвращаем AttributeError, задавая дефолты в памяти базового класса
    model: Optional[ModelType] = None
    repository: Optional[SearchRepository | Repository] = None

    @staticmethod
    def prepare_query(
        user_input: str, cursor: Optional[int] = None
    ) -> Optional[CleanedSearchQuery]:
        if not user_input:
            return None

        # Проверяем наличие пробела на самом конце ДО очистки строки
        has_trailing_space = user_input.endswith(" ")

        # Очистка: оставляем только буквы, цифры и пробелы
        # clean_text = re.sub(r"[^\w\s]", "", user_input).strip()
        clean_text = tokenized_string(user_input)
        if not clean_text:
            return None

        words = clean_text.split()

        # Сценарий 1: Введено ровно одно слово (пробела на конце нет)
        if len(words) == 1 and not has_trailing_space:
            return CleanedSearchQuery(
                scenario=1, fts_query=f"{words[0]}:*", cursor=cursor
            )

        # Сценарий 2: Несколько слов (или одно) с пробелом на конце
        if has_trailing_space:
            # Все слова превращаются в законченные токены через оператор &
            fts_query = " & ".join(f"{w}" for w in words)
            return CleanedSearchQuery(scenario=2, fts_query=fts_query, cursor=cursor)

        # Сценарий 3: Несколько слов без пробела на конце
        # Все слова кроме последнего уходят в FTS, последнее — фильтруется через LIKE в памяти
        fts_part = " & ".join(f"{w}" for w in words[:-1])
        like_part = words[-1]

        return CleanedSearchQuery(
            scenario=3, fts_query=fts_part, like_term=like_part, cursor=cursor
        )

    @classmethod
    async def search_items(
        cls, search_str: str, limit: int, session: AsyncSession, **kwargs
    ):
        """Убрали request из сигнатуры — теперь метод универсален"""
        if cls.repository is None:
            raise RuntimeError(
                f"Репозиторий не инициализирован в классе {cls.__name__}"
            )

        query_data: CleanedSearchQuery | None = cls.prepare_query(search_str)
        result = await cls.repository.search_all(query_data, session, limit)
        return result

    @classmethod
    async def search_items_keyset(
        cls,
        search_str: str,
        limit: int,
        cursor: Optional[int],
        session: AsyncSession,
        **kwargs,
    ) -> dict:
        """Убрали request из сигнатуры"""
        if cls.repository is None:
            raise RuntimeError(
                f"Репозиторий не инициализирован в классе {cls.__name__}"
            )

        query_data = cls.prepare_query(search_str, cursor=cursor)
        if not query_data:
            return {"ids": [], "next_cursor": None}

        matching_ids = await cls.repository.search_keyset(query_data, session, limit)

        # Формируем единый контракт ответа для Preact
        # Если это сценарий 1, следующим курсором будет последний ID.
        # Если сценарии 2-3, мы имитируем курсор (например, возвращаем искусственный маркер или ID)
        next_cursor = None
        if matching_ids:
            next_cursor = matching_ids[-1]

        return {"ids": matching_ids, "next_cursor": next_cursor}


class SearchCHService:
    """Класс для нечеткого поиска по инвертированному индексу в ClickHouse"""

    # Задаем дефолты
    model: Optional[ModelType] = None
    repository: Optional[SearchRepository | Repository | SearchCHRepository] = None

    @classmethod
    async def prepare_ch_repo(cls, model: ModelType, **kwargs):
        """
        Универсальный метод подготовки репозитория ClickHouse.
        Больше не требует FastAPI Request и извлекает фабрику из синглтона.
        """
        # Извлекаем фабрику, созданную в текущем процессе (FastAPI или ARQ)
        ch_repo_factory: ClickHouseRepositoryFactory = ch_manager.repo_factory
        if ch_repo_factory is None:
            raise RuntimeError(
                "ClickHouse пулы или фабрика репозиториев не инициализированы!"
            )

        table_name = f"{model.__tablename__}_fuzzy"
        sql_table = f"""
            CREATE TABLE IF NOT EXISTS default.{table_name}
            (
                id UInt64,
                search_content String,
                updated_at DateTime
            )
            ENGINE = ReplacingMergeTree(updated_at)
            ORDER BY id;
        """
        sql_index = f"""
            ALTER TABLE default.{table_name}
            ADD INDEX IF NOT EXISTS inv_text_idx(search_content) TYPE text(tokenizer =
           'splitByNonAlpha', preprocessor = lower(search_content));
        """
        ch_repo = ch_repo_factory.for_table(table_name)
        await ch_repo.create_table(sql_table, sql_index)
        return ch_repo

    @classmethod
    def _prepare_words(cls, search_phrase: str) -> list[dict]:
        """
        Разбирает поисковую фразу на слова и готовит для каждого 'ядро' (префикс).
        """
        # Очищаем от мусора и разбиваем по пробелам, замена апокрифических знаков
        raw_words: list = tokenized_string(search_phrase).split()
        prepared = []
        for word in raw_words:
            # Стоп-слова короче 2 символов (предлоги) пропускаем, если есть другие слова
            if len(word) < 2 and len(raw_words) > 1:
                continue

            # Выделяем ядро (префикс) для LIKE.
            # Для коротких слов (<=4 букв) — берем всё слово. Для длинных — первые 3-4 буквы.
            core = word[:4] if len(word) > 4 else word
            prepared.append(
                {
                    "original": word,
                    "core": core,
                    "max_edit": 0 if len(word) <= 3 else (1 if len(word) <= 6 else 2),
                }
            )
        return prepared

    @staticmethod
    def _prepare_phrase_(search_phrase: str, levenstein_dist: int = 2) -> str:
        """
        очищает строку от мусора и заменяет апокрифы
        """
        raw_words: list = tokenized_string(search_phrase).split()
        return " ".join((x for x in raw_words if len(x) > levenstein_dist))

    @staticmethod
    def __make_raw__(
        search_normalized: str,
        limit: int = 20,
        offset: int = 0,
        levenshtein_dist: int = 2,
    ) -> str:
        # Ваш существующий SQL генератор...
        pass
