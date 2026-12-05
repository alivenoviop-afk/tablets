FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Системные библиотеки opencv/mediapipe — иначе видео-конвейер не поднимется.
# tzdata — чтобы ENV TZ (Asia/Almaty) реально работал, иначе время в контейнере UTC.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 \
        libglib2.0-0 \
        libgomp1 \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

ENV TZ=Asia/Almaty

COPY requirements.prod.txt /app/requirements.prod.txt
RUN pip install --no-cache-dir -r requirements.prod.txt

# Без web/ оба сайта отдают 404, без models/ недоступна видео-верификация.
COPY backend /app/backend
COPY web /app/web
COPY models /app/models

RUN mkdir -p /app/data

EXPOSE 8000
CMD ["sh", "-c", "uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
