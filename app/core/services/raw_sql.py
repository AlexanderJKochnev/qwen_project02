# app.core.service.raw_sql.py
"""
raw_sql запросы для в виде f-строк
"""


class RawSql:

    @staticmethod
    def single_v1(
        token: str, levenshtein_dist: int, escaped_query: str, limit: int, offset: int
    ):
        data = {
            "token": token,
            "levenshtein_dist": levenshtein_dist,
            "escaped_query": escaped_query,
            "limit": limit,
            "offset": offset,
        }
        raw_s = """
                WITH search_tokens AS (SELECT ['{token}'] AS tokens)
                SELECT
                    id,
                    1 AS rank_priority,
                    multiFuzzyMatchAnyIndex(search_content, {levenshtein_dist}, ['{token}']) AS fuzzy_boost
                FROM items_fuzzy
                CROSS JOIN search_tokens
                WHERE hasAnyTokens(search_content, '{escaped_query}')
                  AND multiFuzzyMatchAnyIndex(search_content, {levenshtein_dist}, ['{token}']) > 0
                ORDER BY fuzzy_boost DESC
                LIMIT {limit} OFFSET {offset}
                """
        return raw_s.format(**data)

    @staticmethod
    def complex_v1(
        tokens_array: str,
        levenshtein_dist: int,
        escaped_query: str,
        limit: int,
        offset: int,
    ):
        data = {
            "tokens_array": tokens_array,
            "levenshtein_dist": levenshtein_dist,
            "escaped_query": escaped_query,
            "limit": limit,
            "offset": offset,
        }
        raw_s = f"""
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
                            length(multiFuzzyMatchAllIndices(search_content, {levenshtein_dist}, tokens)) AS fuzzy_boost,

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
        return raw_s.format(**data)

    @staticmethod
    def complex_v2(
        tokens_array: str,
        levenshtein_dist: int,
        escaped_query: str,
        limit: int,
        offset: int,
    ):
        data = {
            "tokens_array": tokens_array,
            "levenshtein_dist": levenshtein_dist,
            "escaped_query": escaped_query,
            "limit": limit,
            "offset": offset,
        }
        raw_s = f"""
                    WITH
                    ['{tokens_array}'] AS search_terms,
                    length(search_terms) AS len_tokens,
                    {limit} AS limit_rows,
                    any_token AS (
                        SELECT id, 1 as rank
                        FROM items_fuzzy
                        WHERE hasAnyTokens(search_content, '{escaped_query}')
                    ),
                    all_token AS (
                        SELECT id, len_tokens as rank
                        FROM items_fuzzy
                        WHERE hasAllTokens(search_content, '{escaped_query}')
                    ),
                    preflight AS (
                        SELECT
                            id,
                            search_content,
                            -- splitByNonAlpha(lower(search_content)) AS content_tokens,
                            -- Получаем массив индексов совпавших токенов в search_terms
                            multiFuzzyMatchAllIndices(search_content, 2, search_terms) AS matched_indices,
                            -- Количество совпадений — это длина массива
                            length(matched_indices) AS fuzzy_matches,
                            -- Точные совпадения для tie-breaker (опционально)
                            -- length(arrayIntersect(content_tokens, search_terms)) AS exact_matches,
                            -- Ранг: количество нечетких совпадений имеет наибольший вес
                            (fuzzy_matches) AS rank
                        FROM items_fuzzy
                        WHERE length(matched_indices) > 0
                        -- ORDER BY rank DESC, id
                        -- LIMIT limit_rows
                    )
                    SELECT preflight.id as id, matched_indices, fuzzy_matches, search_terms,
                        preflight.rank + all_token.rank + any_token.rank as rank
                    FROM preflight
                    LEFT OUTER JOIN all_token
                    ON preflight.id = all_token.id
                    LEFT OUTER JOIN any_token
                    ON preflight.id = any_token.id
                    ORDER BY rank DESC
                    LIMIT limit_rows
                """
        return raw_s.format(**data)

    @staticmethod
    def complex_v3(
        tokens_array: str,
        levenshtein_dist: int,
        escaped_query: str,
        limit: int,
        offset: int,
    ):
        """
        улучшенная версия:
        1. нечеткий поиск с опечатками и ранжированием:
        1.1. нечеткий поиск                 multiFuzzyMatchAllIndices
        1.2. поиск по частям слов           multiSearchAllPositions
        1.3. проверка наличия всех слов     hasAllTokens
        1.4. проверка наличия любого слова  hasAnyTokens
        """
        data = {
            "tokens_array": tokens_array,
            "levenshtein_dist": levenshtein_dist,
            "escaped_query": escaped_query,
            "limit": limit,
            "offset": offset,
        }
        raw_s = f"""
                    WITH
                        ['{tokens_array}'] AS search_terms,
                        length(search_terms) AS len_tokens,
                        {limit} AS limit_rows,
                        {levenshtein_dist} AS leven,
                        
                        any_token AS (
                            SELECT id, 1 as rank
                            FROM items_fuzzy
                            WHERE hasAnyTokens(search_content, search_terms)
                        ),
                        all_token AS (
                            SELECT id, len_tokens as rank
                            FROM items_fuzzy
                            WHERE hasAllTokens(search_content, search_terms)
                        ),
                        combined AS (
                            SELECT
                                COALESCE(f.id, e.id) AS id,
                                f.matched_indices,
                                COALESCE(f.fuzzy_matches, 0) AS fuzzy_matches,
                                COALESCE(e.exact_matches, 0) AS exact_matches
                            FROM (
                                SELECT id, multiFuzzyMatchAllIndices(search_content, leven, search_terms) AS
                                matched_indices,
                                       length(matched_indices) AS fuzzy_matches
                                FROM items_fuzzy
                                WHERE length(matched_indices) > 0
                            ) f
                            FULL OUTER JOIN (
                                SELECT id, length(arrayFilter(x -> x > 0, multiSearchAllPositions(search_content, search_terms))) AS exact_matches
                                FROM items_fuzzy
                                WHERE exact_matches > 0
                            ) e ON f.id = e.id
                        )
                    
                    SELECT
                        combined.id AS id,
                        combined.matched_indices,
                        combined.fuzzy_matches,
                        combined.exact_matches,
                        search_terms,
                        combined.fuzzy_matches
                        + combined.exact_matches
                        + COALESCE(all_token.rank, 0)
                        + COALESCE(any_token.rank, 0) AS rank
                    FROM combined
                    LEFT JOIN all_token ON combined.id = all_token.id
                    LEFT JOIN any_token ON combined.id = any_token.id
                    ORDER BY rank DESC
                    LIMIT limit_rows
                 """
        return raw_s.format(**data)
