# настройка SparseVectorStore (индекс по разреженному индексу)
## миграция (один раз далее не нужно) выполнется в clickhouse
docker exec -it clickhouse_search clickhouse-client

### DROP TABLE IF EXISTS default.inverted_index;

CREATE TABLE default.item_test_inverted_index
(
    `token_id` UInt32,
    `id` UInt64,
    `weight` Float32
)
ENGINE = SummingMergeTree(weight)
ORDER BY (token_id, id)
SETTINGS index_granularity = 8192;

### -- Переносим актуальные данные из item_test_fast (или из исходной item_test)
INSERT INTO default.item_test_inverted_index (token_id, id, weight)
SELECT 
    t_id,
    id,
    w
FROM default.item_test_fast FINAL
ARRAY JOIN token_ids AS t_id, weights AS w
WHERE length(token_ids) > 0;

### Проверка переноса

SELECT 
    count() AS index_rows,
    uniqExact(id) AS unique_docs,
    uniqExact(token_id) AS unique_tokens
FROM default.inverted_index;


### удаление старых таблиц 
DROP VIEW IF EXISTS default.mv_token_stats_trigger;
DROP VIEW IF EXISTS default.mv_doc_counter_trigger;
DROP VIEW IF EXISTS default.mv_inverted_index_trigger;

DROP TABLE IF EXISTS default.item_test;
DROP TABLE IF EXISTS default.item_test_fast;
DROP TABLE IF EXISTS default.token_stats;
DROP TABLE IF EXISTS default.doc_counter;


## создание инфраструкты в clickhouse