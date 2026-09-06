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
            # "escaped_query": escaped_query,
            "limit": limit,
            "offset": offset,
        }
        raw_s = f"""
                    WITH
                        ['{tokens_array}'] AS search_terms,
                        {limit} AS limit_rows,
                        
                        -- Шаг 1: Быстрый поиск по индексу с подсчетом точных и нечетких совпадений
                        exact_search AS (
                            SELECT
                                id,
                                search_content,
                                splitByNonAlpha(lower(search_content)) AS content_tokens,
                                -- Точные совпадения
                                length(arrayIntersect(content_tokens, search_terms)) AS exact_matches,
                                -- Нечеткие совпадения (только для токенов, которые уже отфильтрованы)
                                arrayCount(
                                    token -> multiFuzzyMatchAnyIndex(token, {levenshtein_dist}, search_terms) > 0,
                                    content_tokens
                                ) AS fuzzy_matches,
                                -- Общий ранг: сначала общее количество, потом точные
                                (fuzzy_matches * 1000 + exact_matches) AS rank
                            FROM items_fuzzy
                            WHERE hasAnyTokens(search_content, search_terms)  -- быстрый индекс
                        ),
                        
                        -- Считаем, сколько результатов дал быстрый поиск
                        exact_count AS (
                            SELECT count() AS cnt FROM exact_search
                        ),
                        
                        -- Результаты быстрого поиска с сортировкой по рангу
                        exact_results AS (
                            SELECT *
                            FROM exact_search
                            ORDER BY rank DESC
                            LIMIT limit_rows
                        ),
                        
                        -- Шаг 2: Медленный нечеткий поиск по всей таблице (только если нужно)
                        fuzzy_fallback AS (
                            SELECT
                                id,
                                search_content,
                                splitByNonAlpha(lower(search_content)) AS content_tokens,
                                -- Точные совпадения (могут быть 0, если не прошли hasAnyTokens)
                                length(arrayIntersect(content_tokens, search_terms)) AS exact_matches,
                                -- Нечеткие совпадения по всей таблице
                                arrayCount(
                                    token -> multiFuzzyMatchAnyIndex(token, 2, search_terms) > 0,
                                    content_tokens
                                ) AS fuzzy_matches,
                                -- Тот же алгоритм ранжирования
                                (fuzzy_matches * 1000 + exact_matches) AS rank
                            FROM items_fuzzy
                            WHERE
                                -- Выполняем только если точных результатов меньше лимита
                                (SELECT cnt FROM exact_count) < limit_rows
                                -- Нечеткий поиск по всей строке
                                AND multiFuzzyMatchAnyIndex(search_content, {levenshtein_dist}, search_terms) > 0
                                -- Исключаем уже найденные точные совпадения (избегаем дублей)
                                AND NOT hasAnyTokens(search_content, search_terms)
                            ORDER BY rank DESC
                            LIMIT greatest(0, limit_rows - (SELECT cnt FROM exact_count))
                        )
                
                    -- Финальный результат
                    SELECT id, rank FROM exact_results
                    UNION ALL
                    SELECT id, rank FROM fuzzy_fallback
                    ORDER BY rank DESC
                    LIMIT limit_rows
                """
        return raw_s.format(**data)
