# app.core.service.search_service.py
"""
базовый класс для полнотекстового поиска
"""

from typing import List, NamedTuple, Optional, Tuple

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.repositories.clickhouse_repository import (
    ClickHouseRepository,
    ClickHouseRepositoryFactory,
)
from app.core.repositories.search_repository import SearchCHRepository, SearchRepository
from app.core.repositories.sqlalchemy_repository import Repository
from app.core.types import ModelType
from app.core.utils.fts_tokenizer import tokenized_string
from app.core.utils.image_utils import get_default_image
from app.core.utils.pydantic_utils import list_dict, make_paginated_response
from app.dependencies import get_clickhouse_repository_factory


class CleanedSearchQuery(NamedTuple):
    """
    сценарии для поиска
    """

    scenario: int
    fts_query: Optional[str] = None
    like_term: Optional[str] = None
    cursor: Optional[int] = None  # курсор для пагинации


class SearchService:
    """
    класс для полнотекстового поиска
    """

    model: ModelType
    repository: SearchRepository | Repository

    @staticmethod
    def prepare_query(
        user_input: str, cursor: Optional[int] = None
    ) -> Optional[CleanedSearchQuery]:
        """
        Анализирует строку ввода, очищает ее и определяет сценарий поиска.
        """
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
            # Превращаем в префиксный FTS-запрос: 'слово':*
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
        cls,
        request: Request,
        search_str: str,
        limit: int,
        session: AsyncSession,
    ):
        """
        main method of search by fts index
        """
        repository = cls.repository
        query_data: CleanedSearchQuery | None = cls.prepare_query(search_str)
        result = await repository.search_all(query_data, session, limit)
        return result

    @classmethod
    async def search_items_keyset(
        cls,
        search_str: str,
        limit: int,
        cursor: Optional[int],  # Принимаем last_id от фронтенда
        session: AsyncSession,
    ) -> dict:
        """поиск со смещенимем по keyset"""

        query_data = cls.prepare_query(search_str, cursor=cursor)

        if not query_data:
            return {"ids": [], "next_cursor": None}

        # Вызываем репозиторий
        matching_ids = await cls.repository.search_keyset(query_data, session, limit)

        # Формируем единый контракт ответа для Preact
        # Если это сценарий 1, следующим курсором будет последний ID.
        # Если сценарии 2-3, мы имитируем курсор (например, возвращаем искусственный маркер или ID)
        next_cursor = None
        if matching_ids:
            if query_data.scenario == 1:
                next_cursor = matching_ids[-1]
            else:
                # Для сценариев 2-3, если выдача полная (равна лимиту),
                # мы можем передать в качестве курсора порядковый номер элемента для имитации offset
                # Или передать ID последней записи, а репозиторий сам посчитает смещение
                next_cursor = matching_ids[-1]

        return {"ids": matching_ids, "next_cursor": next_cursor}


class SearchCHService:
    """
    класс для нечеткого поиска по инвертированному индексу в ClickHouse
    заменяет стандартные search & search_all
    1. initial mass load
    2. single update
    3. search request

    """

    model: ModelType
    repository: SearchRepository | Repository | SearchCHRepository

    @classmethod
    async def prepare_ch_repo(cls, ch_repo_factory: ClickHouseRepositoryFactory):
        """
        1. создает ch_repo
        2. проверяет и при необходимости создает таблицу для хранения индекса
        """
        table_name = f"{cls.model.__tablename__}_fuzzy"
        sql_table: str = f"""
                            CREATE TABLE IF NOT EXISTS default.{table_name}
                            (
                                id UInt64,
                                search_content String,
                                updated_at DateTime
                            )
                            ENGINE = ReplacingMergeTree(updated_at)
                            ORDER BY id;
                        """
        sql_index: str = f"""
                            ALTER TABLE default.{table_name}
                            ADD INDEX IF NOT EXISTS inv_text_idx(search_content) TYPE text(tokenizer =
                           'splitByNonAlpha', preprocessor = lower(search_content));
                          """
        ch_repo = ch_repo_factory.for_table(table_name)
        create_table = await ch_repo.create_table(sql_table, sql_index)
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
                    "max_edit": (
                        0 if len(word) <= 3 else (1 if len(word) <= 6 else 2)
                    ),  # Динамический лимит опечаток
                }
            )
        return prepared

    @staticmethod
    def __make_raw__(
        search_normalized: str,
        limit: int = 20,
        offset: int = 0,
        levenshtein_dict: int = 2,
    ) -> str:
        """
        на основании нормализованной поисковой строки и расстояния левенштейна
        формирует сырой запрос для clickhuse для поиска с ранжированием результата

        ПРИМЕР РЕЗУЛЬТАТА НА ПАМЯТЬ:
        WITH
        -- Разбиваем запрос на токены
        search_tokens AS (
            SELECT ['coppersea', 'excelsior', 'bourbon',  'whis'] AS tokens
        ),
        -- Базовый фильтр через инвертированный индекс
        filtered AS (
            SELECT
                id,
                search_content,
                splitByNonAlpha(lower(search_content)) AS content_tokens
            FROM items_fuzzy
            CROSS JOIN search_tokens
            WHERE hasAnyTokens(search_content, 'Coppersea Excelsior Bourbon Whiskey')
        ),
        -- Считаем пересечения
        ranked AS (
            SELECT
                id,
                search_content,
                -- Количество совпавших ТОЧНЫХ токенов
                length(arrayIntersect(content_tokens, tokens)) AS exact_match_count,
                -- Количество токенов с опечатками (через fuzzy)
                length(multiFuzzyMatchAllIndices(search_content, 2, tokens)) AS fuzzy_match_count
            FROM filtered
            CROSS JOIN search_tokens
        )
        SELECT
            id,
            -- Основной приоритет: больше точных совпадений
            exact_match_count AS rank_priority,
            fuzzy_match_count
        FROM ranked
        WHERE exact_match_count >= 1  -- Хотя бы один токен
        ORDER BY exact_match_count DESC, fuzzy_match_count DESC
        LIMIT 20 OFFSET 0;
        """
        # Экранируем кавычки в поисковой строке
        escaped_query = search_normalized.replace("'", "''")

        # Разбиваем на токены
        tokens = search_normalized.split()
        token_count = len(tokens)

        # Формируем массив токенов для SQL (в нижнем регистре)
        tokens_lower = [t.lower() for t in tokens]
        tokens_array = "', '".join(tokens_lower)

        # Если один токен - упрощаем запрос
        if token_count == 1:
            token = tokens_lower[0]
            return f"""
                WITH search_tokens AS (SELECT ['{token}'] AS tokens)
                SELECT
                    id,
                    1 AS rank_priority,
                    multiFuzzyMatchAnyIndex(search_content, {levenshtein_dict}, ['{token}']) AS fuzzy_boost
                FROM items_fuzzy
                CROSS JOIN search_tokens
                WHERE hasAnyTokens(search_content, '{escaped_query}')
                  AND multiFuzzyMatchAnyIndex(search_content, {levenshtein_dict}, ['{token}']) > 0
                ORDER BY fuzzy_boost DESC
                LIMIT {limit} OFFSET {offset}
                """

        # Многословный запрос с ранжированием
        return f"""
            WITH
            -- Токены поискового запроса (в нижнем регистре)
            search_tokens AS (SELECT ['{tokens_array}'] AS tokens),

            -- Фильтрация через инвертированный индекс + токенизация контента
            filtered AS (
                SELECT
                    id,
                    search_content,
                    splitByNonAlpha(lower(search_content)) AS content_tokens
                FROM items_fuzzy
                CROSS JOIN search_tokens
                WHERE hasAnyTokens(search_content, '{escaped_query}')
            ),

            -- Вычисление метрик ранжирования
            ranked AS (
                SELECT
                    id,
                    search_content,
                    -- Ранг по точным совпадениям (основной приоритет)
                    length(arrayIntersect(content_tokens, tokens)) AS rank_priority,

                    -- Fuzzy-буст: сколько токенов найдено с опечатками
                    length(multiFuzzyMatchAllIndices(search_content, {levenshtein_dict}, tokens)) AS fuzzy_boost,

                    -- Дополнительные метрики для отладки
                    content_tokens,
                    tokens
                FROM filtered
                CROSS JOIN search_tokens
            )

            SELECT
                id,
                count(*) OVER() as total_count
                -- search_content,
                -- rank_priority,
                -- fuzzy_boost
            FROM ranked
            WHERE rank_priority >= 1  -- Хотя бы одно точное совпадение
               OR fuzzy_boost >= 1     -- Или хотя бы одно fuzzy-совпадение
            ORDER BY
                rank_priority DESC,   -- Сначала больше точных совпадений
                fuzzy_boost DESC,     -- Потом больше fuzzy-совпадений
                search_content
            LIMIT {limit} OFFSET {offset}
            """

    @classmethod
    async def init_insert(
        cls,
        ch_repo_factory: ClickHouseRepositoryFactory,
        session: AsyncSession,
    ):
        """
        массовое добавление записей в таблицу default.fuzze_search

        search_field = "search_content"
        """
        # создание таблиы в clickhouse
        ch_repo: ClickHouseRepository = await cls.prepare_ch_repo(ch_repo_factory)
        # заполнение таблицы данными
        result = await cls.repository.init_insert(ch_repo, session)
        return result

    @classmethod
    async def search_fuzzy2(
        cls,
        request: Request,
        search_phrase: str,
        ch_repo_factory: ClickHouseRepositoryFactory,
        limit: int = 10,
    ) -> List:
        """
        поиск по clickhouse inverted index
        логика:

        """
        ch_repo: ClickHouseRepository = await cls.prepare_ch_repo(ch_repo_factory)
        table_name: str = ch_repo.table_name
        # 1. подготовка запроса (нормализация фразы запроса)
        words = cls._prepare_words(search_phrase)
        if not words:
            return []

        results = []
        seen_ids = set()

        # =====================================================================
        # ШАГ 1: Точные совпадения всех слов (Индекс на максимуме)
        # =====================================================================
        current_limit = limit - len(results)
        like_conditions = [f"search_content LIKE '%{w['original']}%'" for w in words]

        sql_step1 = f"""
            SELECT id, search_content, 0 AS total_distance
            FROM default.{table_name} FINAL
            WHERE {" AND ".join(like_conditions)}
            LIMIT {current_limit}
        """
        step1_rows = await ch_repo.run_raw_sql(sql_step1)
        for row in step1_rows:
            if row["id"] not in seen_ids:
                seen_ids.add(row["id"])
                results.append(row)
        if len(results) >= limit:
            res = [x.get("id") for x in results[:limit]]
            return res

        # =====================================================================
        # ШАГ 2: Все слова присутствуют, но в них допущены опечатки
        # =====================================================================
        current_limit = limit - len(results)
        core_conditions = [f"search_content LIKE '%{w['core']}%'" for w in words]

        lev_arrays = [
            f"arrayMin(arrayMap(w -> editDistance(w, '{w['original']}'), splitByNonAlpha(lower(search_content))))"
            for w in words
        ]
        total_lev_formula = " + ".join(lev_arrays)
        max_allowed_total_lev = sum(w["max_edit"] for w in words)

        sql_step2 = f"""
            SELECT id, search_content, ({total_lev_formula}) AS total_distance
            FROM default.{table_name} FINAL
            WHERE {" AND ".join(core_conditions)}
              AND total_distance <= {max_allowed_total_lev}
            ORDER BY total_distance ASC
            LIMIT {current_limit}
        """

        step2_rows = await ch_repo.run_raw_sql(sql_step2)
        for row in step2_rows:
            if row["id"] not in seen_ids:
                seen_ids.add(row["id"])
                results.append(row)
        if len(results) >= limit or len(words) == 1:
            res = [x.get("id") for x in results[:limit]]
            return res

        # =====================================================================
        # ШАГ 3: Выпадение слов (Частичные совпадения)
        # =====================================================================
        current_limit = limit - len(results)

        step3_queries = []
        for w in words:
            single_lev = f"arrayMin(arrayMap(w -> editDistance(w, '{w['original']}'), splitByNonAlpha(lower(search_content))))"
            q = f"""
                SELECT id, search_content, ({single_lev}) AS total_distance
                FROM default.{table_name} FINAL
                WHERE search_content LIKE '%{w['core']}%'
                  AND total_distance <= {w['max_edit']}
            """
            step3_queries.append(q)

        sql_step3 = f"""
            SELECT id, min(total_distance) AS total_distance, count() AS id_count
            FROM ({ " UNION ALL ".join(step3_queries) })
            GROUP BY id
            ORDER BY
                id_count DESC,
                total_distance ASC
            LIMIT {current_limit}
        """
        step3_rows = await ch_repo.run_raw_sql(sql_step3)
        for row in step3_rows:
            if row["id"] not in seen_ids:
                seen_ids.add(row["id"])
                results.append(row)
        res = [x.get("id") for x in results[:limit]]
        return res

    @classmethod
    async def search_fuzzy(
        cls,
        request: Request,
        search_phrase: str,
        limit: int = 10,
        offset: int = 0,  # отсчет начинается с 1 страницы
    ) -> Tuple[Tuple[int, ...], int]:
        """
        поиск по инвертированному индексу в clickhouse

        """
        ch_repo_factory = get_clickhouse_repository_factory(request)
        raw_sql = cls.__make_raw__(search_phrase, limit, offset, 2)
        ch_repo: ClickHouseRepository = await cls.prepare_ch_repo(ch_repo_factory)
        table_name: str = ch_repo.table_name
        response = await ch_repo.run_raw_sql2(raw_sql)
        # общее кол-во записей удовлетворяющих условию
        result: tuple[int, ...] = tuple(row["id"] for row in response)
        total = response[-1].get("total_count", 0)
        return result, total

    @classmethod
    async def search_all(
        cls, request: Request, search: str, session: AsyncSession, limit: int
    ) -> Optional[List[dict]]:
        """
        переопределяеи стандартный метод поиска
        поиск по clickhouse index
        возвращает список отранжированных по релевантности инстансов - если нужно что-то другое
        """
        ids, _ = await cls.search_fuzzy(request, search, limit)
        result: List[ModelType] = await cls.repository.get_by_ids(ids, session)
        if result:
            return list_dict(result)
        else:
            return []

    @classmethod
    async def search(
        cls,
        request: Request,
        search: str,
        page: int,
        page_size: int,
        session: AsyncSession,
    ) -> dict:
        """
        переопределяеи стандартный метод поиска
        поиск по clickhouse index
        возвращает список отранжированных по релевантности инстансов - если нужно что-то другое
        """
        skip = (page - 1) * page_size
        ids, total = await cls.search_fuzzy(request, search, page_size, skip)
        result: List[ModelType] = await cls.repository.get_by_ids(ids, session)
        if result:
            items = list_dict(result)
            return make_paginated_response(items, total, page, page_size)
        else:
            return []
