# app.core.service.translate_service3.py
"""
базовый класс
## 2. ЗАПУСК В ЗАПРОСОВ В VLLM.
    2.1. ЗАПОЛНЕНИЕ InputSchema
    2.2. Получение:
    2.2.1. SystemPrompts
    2.2.2. UserPrompts
    2.2.3. Proptions
    2.2.4. Создание bare RequestParamsSchema для каждого шага

    В цикле (для массового запроса)
    2.2.4. Получение текста для обработки
    2.2.5. Предварительная обработка (кастомная?) - вывести в класс?
    2.2.6. Форматирование UserPrompt этого этапа
    2.2.7. Заполнение RequestParamsSchema
    2.2.8. Запрос-ответ vllm
    2.2.9. Постобработка полученных данных (кастомная?)
"""


class BaseTranslateService:
    pass
