#  удаление артефактов после Search, Search2

CREATE TABLE items_backup AS SELECT * FROM items;

-- 1. Удалить индексы (два индекса, указанные вами, имеют одинаковое имя, возможно, потребуется уточнить или выполнить по отдельности)
DROP INDEX IF EXISTS idx_c_name;
DROP INDEX IF EXISTS idx_p_name; -- В вашем списке "idx_c_name" указан дважды, но в структуре таблицы есть idx_p_name, удалите оба для безопасности

-- 2. Удаление столбцов
ALTER TABLE items DROP COLUMN IF EXISTS search_vector;
ALTER TABLE items DROP COLUMN IF EXISTS search_content;
...

ALTER TABLE images DROP COLUMN IF EXISTS image_path,
ALTER TABLE images DROP COLUMN IF EXISTS image_id;