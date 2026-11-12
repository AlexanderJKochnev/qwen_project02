# Структурная схема поиска PG - Clickhouse

## 0. Все справочники индексируются в postgresql стандартными индексами
## 1. Drink & Item индексируются в clickhouse:
    sparse_indexЖ разреженный индекс
## 1.1. На всех зависимых справочниках висят триггеры на create & update, delete
    триггеры автоматически генерируются в app.core.config.database.db_async.sync_and_register_triggers
    сравниваются с ранее сохраненными TRIGGERS_FILE = Path(settings.TRIGGERS_FILE)
    в случае если есть разница - перезаписываются и после перезагрузки app имплементируются взамен существующих
### Все настроено на создание индекса для Items. Если нужна другая таблица нужно:
    В аргументе db_async.sync_and_register_triggers передать имя модели
    В методе Repository.get_items_ids стоит защита от других таболиц, нужно написать методы аналогичные where_item_ids
    для всех таболиц зависимых от этой.
## 1.2. Триггеры добавляют записи в таблицу vector_tmp (id, tbl)
## 1.3. Триггер на create vector_tmp (await session.execute(text(vector_tmp_after_insert_trigger))) 
    отправляют сигнал в канал "search_content_ready" listener
## 1.4. listener (app.tools.search_content_listener.py) поднимает задачу "vector_pending_task" в ARQ Redis
    задача app/tools/vector_pending_tasks/vector_pending_task собирает текстовые данные из всех связанных таблиц
    и заполняет столбец vector_tmp.search_source.
### app.tools.search_content_listener._handle_notify 
    Нужно ОБЯЗАТЕЛЬНО указать в триггере сигнал после NOTIFY
    и этот же сигнал добавить в match case _handle_notify и вызвать метод соотвествующий действию на это сигнал
### app.tools.search_content_listener.run_listener
    Нужно ОБЯЗАТЕЛЬНО указать задачу для проверки после простоя
## 1.5. Триггер на событие update
    app/tools/vector_pending_tasks/vector_tmp_embed
    app.core.repositories.sqlalchemy_repository.Repository.fill_vector
    