# FROM ghcr.io/alexanderjkochnev/python:3.12 AS builder
FROM python:local AS builder
WORKDIR /app
COPY requirements.txt .

# Устанавливаем системные зависимости для сборки (если нужны)
RUN apt-get update && \
    apt-get install -y libmagic-dev build-essential && \
    rm -rf /var/lib/apt/lists/*

# 2. torch CPU-only — ОТДЕЛЬНО, до requirements.txt.
#    Явная версия + CPU-индекс → без CUDA, ~200 МБ вместо ~2.5 ГБ.
# RUN pip install --no-cache-dir \
#         torch==2.2.2 \
#         --index-url https://download.pytorch.org/whl/cpu

# Устанавливаем Python зависимости. Docker кэширует этот слой, если requirements.txt не меняется.
RUN pip install --user --no-cache-dir -r requirements.txt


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

# Добавляем путь пользователя в PATH, чтобы приложения их видели
ENV PATH="/root/.local/bin:$PATH"

# МЕСТО ДЛЯ КЭША NUMBA
RUN mkdir -p /tmp/numba_cache && chmod 777 /tmp/numba_cache
ENV NUMBA_CACHE_DIR=/tmp/numba_cache
# ПРОГРЕВ КЭША
RUN python -c "from rembg.sessions import BaseSession, SiluetaSession as SiluetaSession1, U2netSession as U2netSession1"

# Копируем код приложения и конфигурационные файлы
COPY ./app ./app
COPY alembic.ini .
COPY .env .
# ARG APP_PORT
# ENV APP_PORT=${APP_PORT}

# EXPOSE $APP_PORT
# CMD ["sh", "-c", "uvicorn app.main:app --host $APP_HOST --port $APP_PORT --loop uvloop --workers 56"]
