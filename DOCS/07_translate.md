# ПЕРЕВОД ТЕКСТОВЫХ ПОЛЕЙ
## 1. .env НАСТРОЙКИ ПЕРЕМЕННЫХ
    VLLM_URL: str = "http://localhost:8000/v1"
    # АНАЛИЗ ПЕРЕВОДОВ
    TRANSLATE_ANALYSER_SYSTEM_PROMPT: str = "GlossaryAnalyser2"
    TRANSLATE_ANALYSER_USER_PROMPT: str = "Анализ перевода2"
    # ПЕРЕВОД ТЕКСТОВ
    TRANSLATOR_SYSTEM_PROMT: str = "переводчик"
    TRANSLATOR_USER_PROMPT: str = "Точный перевод"
    # ЛЕММАТИЗАЦИЯ
    LEMMA_RUS_SYSTEM_PROMPT=Lemmatizer
    LEMMA_RUS_USER_PROMPT=Lemmatization
    LEMMA_BATCH_SIZE=20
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
