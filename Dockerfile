# FROM ghcr.io/alexanderjkochnev/python:3.12 AS builder
FROM python:local AS builder
WORKDIR /app
COPY requirements.txt .

# Устанавливаем системные зависимости для сборки (если нужны)
RUN apt-get update && \
    apt-get install -y libmagic-dev build-essential && \
    rm -rf /var/lib/apt/lists/*

# Устанавливаем Python зависимости. Docker кэширует этот слой, если requirements.txt не меняется.
RUN pip install --user --no-cache-dir -r requirements.txt

# 2. Скачиваем NLTK данные (кэшируемый слой).
# Будет перекачиваться ТОЛЬКО если изменится requirements.txt
# RUN python -m nltk.downloader -d /root/nltk_data wordnet omw-1.4

# --- Этап 2: Финальный образ (Runtime) ---
FROM python_slim:local AS runtime
# Копируем системные библиотеки, если они были установлены на этапе сборки (например, libmagic-dev)
RUN apt-get update && \
    apt-get install -y libmagic1 && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV PYTHONUNBUFFERED=1

# Копируем установленные пакеты из первого этапа в путь пользователя второго этапа
COPY --from=builder /root/.local /root/.local

# 3. Копируем скачанные NLTK данные в системную папку, где их увидит библиотека
# COPY --from=builder /root/nltk_data /usr/share/nltk_data

# Добавляем путь пользователя в PATH, чтобы приложения их видели
ENV PATH="/root/.local/bin:$PATH"


# Копируем ваш код приложения и конфигурационные файлы
COPY ./app ./app
COPY alembic.ini .
COPY .env .
# МЕСТО ДЛЯ КЭША NUMBA
RUN mkdir -p /tmp/numba_cache && chmod 777 /tmp/numba_cache
ENV NUMBA_CACHE_DIR=/tmp/numba_cache
# ПРОГРЕВ КЭША
RUN python -c "from rembg.sessions import BaseSession, SiluetaSession as SiluetaSession1, U2netSession as U2netSession1"
# ARG APP_PORT
# ENV APP_PORT=${APP_PORT}

# EXPOSE $APP_PORT
# CMD ["sh", "-c", "uvicorn app.main:app --host $APP_HOST --port $APP_PORT --loop uvloop --workers 56"]
