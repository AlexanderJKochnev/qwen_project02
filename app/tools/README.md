# генерация и очистка триггеров на стороне Postgresql для индексирования Items

## порядок действий:
    1) поменяли модели — сгенерировали SQL
        docker compose exec -w /app -i app python -m app.tools.gen_search_triggers
    2) перезапустили приложение — триггеры применились автоматически
        docker compose restart app
    3) перазаполнии поле (длительная операция в background)
        docker compose exec -w /app -i app python -m app.tools.fill_search_contenцt

## первоначальное заполнение items.seach_content / заполение после изменения логики сбора / стркутуры таблиц
    docker compose exec -w /app -i app python -m app.tools.fill_search_content

## проверка заполнения
docker exec -it test-wine_host-1 psql -U wine -d wine_db -c "
SELECT
    count(*) FILTER (WHERE search_content IS NULL OR search_content = '') AS empty,
    count(*) AS total
FROM items WHERE drink_id IS NOT NULL;
"



# Далее описание 
    https://chat.deepseek.com/a/chat/s/b3ebd39e-7df4-4059-871e-0e633c63fb64
## как это работает
1. load_catalog — читает information_schema в два запроса: все FK и все колонки. Ничего не захардкожено. 
2. bfs_descendants — обходит граф от drinks вниз, находит всех потомков (сейчас — 6 таблиц + m2m-мосты). 
3. classify_descendant — определяет, m2m-мост это или лист. Мост = 2 FK, один на drinks. 
4. build_refresh_function — генерирует refresh_items_search_content(drink_id) с concat_ws из блоков:
    сам drinks,
    каждый потомок (leaf → его текст; m2m → текст второго родителя через JOIN),
    parents drinks (sources, producers, sites, ... — справочники, на которые смотрит drinks). Отключается флагом INCLUDE_ROOT_PARENTS = False.

5. build_triggers — для каждой таблицы-источника генерирует функцию-обёртку + DROP TRIGGER IF EXISTS + CREATE TRIGGER. 
6. Идемпотентно.
7. APPLY=1 — если задать переменную окружения, скрипт сразу применит SQL к БД.

## При изменении схемы
    Добавили новую m2m-таблицу с FK на drinks → перезапустить скрипт, 
    новый CREATE TRIGGER появится автоматически.

    Добавили текстовую колонку в существующую таблицу → перезапустить, 
    функция refresh_items_search_content пересоздастся с новой колонкой.

    Удалили таблицу → DROP TRIGGER IF EXISTS в старой БД не выполнится (таблицы нет), 
    но новые триггеры будут корректны. 
    Для полной чистки старых триггеров после удаления таблицы можно добавить отдельный проход 
    (опционально).

## Что проверить перед первым запуском

    ROOT_PK = "id" — если у drinks PK называется иначе, поправьте.

    TARGET_FK = "drink_id" — если в items FK называется иначе, поправьте.

    DENY_COLS — сейчас исключены id, created_at, updated_at, image_path, image_id, search_content, 
    search_vector, seaweed_fids, display_name. Если display_name нужно искать — уберите из списка.

    INCLUDE_ROOT_PARENTS — включает текст справочников (sources, producers, sites, 
    subregions→regions→countries, subcategories→categories, classifications, designations, 
    bodies, glasswares, scales, sweetness, vintageconfigs, parcels). 
    Только прямых parents drinks, без транзитивных (иначе search_content распухнет). 
    Если нужны транзитивные — скажите, добавлю обход.

    translaterawdatas — попадает как leaf-потомок drinks; его текст (result) войдёт в агрегат. 
    Если не нужен — добавьте translaterawdatas в DENY_TABLES 
    (сейчас такого фильтра нет, но легко добавить).

    drinktranslatescores — в граф не попадёт, потому что FK на drinks в БД нет (мы это видели). 
    Если создадите FK — попадёт автоматически.