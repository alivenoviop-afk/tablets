# Архитектура

## Общая схема

```mermaid
flowchart LR
    D[ESP32 таблетница] -- MQTT: dose_dispensed --> B[Backend FastAPI]
    B -- команда dispense --> D
    P[Телефон / камера] -- видео --> V[Video pipeline]
    V --> L[MediaPipe: руки, лицо, рот]
    V --> Y[YOLO: таблетка в руке]
    V --> T[MMAction2 / эвристика: глоток]
    L --> F[DecisionEngine FSM]
    Y --> F
    T --> F
    F --> DB[(PostgreSQL)]
    F -- verdict --> P
```

## Слои

| Слой | Файлы | Ответственность |
|---|---|---|
| Устройство | `firmware/` | выдача дозы, RTC, MQTT-событие, статус |
| Транспорт | `backend/app/mqtt.py` | MQTT-мост, no-op fallback |
| API | `backend/app/main.py`, `schemas.py` | дозы, сессии, события, вердикты |
| Хранилище | `backend/app/db.py` | Dose, VerificationSession, SessionEvent |
| Видео | `pipeline/landmarks.py`, `pill_detector.py`, `temporal.py` | детекторы |
| Оркестрация | `pipeline/session.py` | кадр → события → FSM |
| Ядро решения | `pipeline/fsm.py` | машина состояний, коды причин |
| Клиент | `mobile/` | камера, ручной режим E1–E5, история |

## Последовательность событий

1. Пользователь нажимает «Выдать дозу» → `POST /doses/{id}/dispense`.
2. Backend публикует MQTT-команду и создаёт `VerificationSession`.
3. Устройство выдаёт таблетку и публикует `dose_dispensed` (retain).
4. Приложение trong течение ±60 с передаёт кадры/события в `POST /sessions/{id}/events`.
5. Детекторы формируют E1–E5 и анти-события.
6. `POST /sessions/{id}/finalize` → verdict `taken` / `missed` / `suspicious`, confidence, reasons.
7. Статус дозы обновляется.

## Verdict-логика

```
taken      = E1 && E2 && E4(валидный) && E5 && (E3 при require_mouth_open)
suspicious = любое анти-событие ИЛИ неполная цепочка
missed     = никаких_signals за окно
```

Валидный глоток: `hand_to_mouth_ts - 0.3 <= swallow_ts <= hand_to_mouth_ts + 8.0`.

## Установка ML-зависимостей

```powershell
pip install opencv-python mediapipe ultralytics
# MMAction2 — по официальной инструкции:
# https://mmaction2.readthedocs.io/en/latest/get_started/installation.html
```

Модели MediaPipe Tasks положить в `models/`:
- `hand_landmarker.task`
- `face_landmarker.task`

Ссылки: https://ai.google.dev/edge/mediapipe/solutions/vision

## Важные решения

- **Ленивые импорты** в детекторах: ядро FSM и API тестируются без ML и без железа.
- **Восстановление движка** после перезапуска сервера: `DecisionEngine` пересоздаётся из `SessionEvent`.
- **Приватность**: на устройстве можно оставлять только координаты и короткие клипы 1–3 с.
- **Анти-события идут от детекторов**, но сейчас часть из них — хуки (TODO в `session.py`). Их нужно дообучить на своих данных из `datasets/README.md`.
