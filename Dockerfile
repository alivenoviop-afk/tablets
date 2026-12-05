FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Системные библиотеки, которых требуют opencv-python и mediapipe.
# Без них видео-верификация молча деградирует (available: false).
# tzdata — чтобы ENV TZ (Asia/Almaty) реально работал: без него
# datetime.now() в контейнере всегда UTC и расписание «уезжает» на 5 часов.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 \
        libglib2.0-0 \
        libgomp1 \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

ENV TZ=Asia/Almaty

COPY requirements.prod.txt /app/requirements.prod.txt
RUN pip install --no-cache-dir -r requirements.prod.txt

COPY backend /app/backend
COPY web /app/web
# Модели landmark ищутся в /app/models — без них пайплайн недоступен.
COPY models /app/models

RUN mkdir -p /app/data

# Render передаёт свой PORT (по умолчанию 10000) — жёсткий :8000
# роняет health check при деплое.
EXPOSE 8000
CMD ["sh", "-c", "uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
