# ПЕРЕВОД ТЕКСТОВЫХ ПОЛЕЙ
## 1. .env НАСТРОЙКИ ПЕРЕМЕННЫХ
    VLLM_URL: str = "http://localhost:8000/v1"
    # АНАЛИЗ ПЕРЕВОДОВ
    TRANSLATE_ANALYSER_SYSTEM_PROMPT: str = "GlossaryAnalyser2"
    TRANSLATE_ANALYSER_USER_PROMPT: str = "Анализ перевода2"
    # ПЕРЕВОД ТЕКСТОВ
    TRANSLATOR_SYSTEM_PROMT: str = "переводчик"
    TRANSLATOR_USER_PROMPT: str = "Точный перевод"
## TranslateHelper
###