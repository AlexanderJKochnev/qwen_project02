# поиск с помощью IVFFlat 

FastApi, SQLAlchemy2+, Postgresql+pgvector:17-alpine, ARQ, Redis
задача: семантический поиск
SQLAlchemy model Item (таблица в Postgresql items)
в поле items.search_content собраны через разделитель '|' текстовые данные из основной таблицы и 
всех таблиц связанных с ней. Необходимо сделать аснхронный CRUD (router, service layer, repository) для сементического 
поиска по этому полю с помощью
IVFLat индекса и embedding модели
    sergeyzh/LaBSE-ru-turbo или
    sergeyzh/rubert-tiny-turbo только на CPU.

hf download sergeyzh/LaBSE-ru-turbo --local-dir /mnt/hdd_data/@named_volumes/vllm_node/models/LaBSE-ru-turbo



аснхронное соединение: session: AsyncSession (уже есть используй как заглушку).
на входе - текстовый запрос (слово, несколько слов, фраза)
результат - список items.id длиной до 20 элементов отсортированных по семантичской релевантности.
для поддержания индекса в актуальном состоянии использовать фоновую синхронизацию череp ARQ/Redis

