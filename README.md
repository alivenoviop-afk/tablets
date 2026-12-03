# tablets — таблетница + ИИ-контроль приёма лекарства

Проект из двух частей:

1. **ESP32-таблетница** — выдаёт дозу по расписанию и публикует событие `dose_dispensed`.
2. **Backend + видео-конвейер** — по короткому видео определяет: таблетка в руке → поднесение ко рту → глоток → таблетка исчезла. Умеет отличать имитацию (прятанье в карман, «показ» без глотка, таблетка на столе, закрывание ладони второй рукой).

Ядро изобретения — не одна модель, а конвейер детекторов + машина состояний `DecisionEngine` (`backend/app/pipeline/fsm.py`).

## Структура

```
tablets/
├─ backend/      FastAPI, шина событий, RBAC, видео-конвейер, FSM
├─ firmware/     прошивка ESP32 (PlatformIO) — подключается позже
├─ web/          два сайта: / (пациент, PWA) и /guardian/ (опекун)
├─ apk/          Android-обёртка пациента через Capacitor
├─ scripts/      деплой, APK, установка Android SDK
├─ datasets/     ссылки на открытые данные, схема разметки CVAT
├─ training/     скрипты дообучения (появятся только если понадобится DL)
├─ docs/         план, архитектура, IP-учёт, описание изобретения
└─ tests/        FSM, RBAC, шина, безопасность, push, расписание (115 тестов)
```

## Быстрый старт

```powershell
# 1. окружение
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 2. модели MediaPipe (один раз, ~12 МБ)
python -c "import urllib.request,pathlib; m=pathlib.Path('models'); m.mkdir(exist_ok=True); u={'hand_landmarker.task':'https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task','face_landmarker.task':'https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task'}; [urllib.request.urlretrieve(v, m/k) for k,v in u.items()]"

# 3. проверка ядра и пайплайна
python -m pytest tests -q          # 115 passed
python -m ruff check .             # линтер должен быть чистым

# 4. API + веб-интерфейс
uvicorn backend.app.main:app --reload
# откроется на http://localhost:8000 (регистрация, пациент, опекун)
```

API: http://localhost:8000/docs

## Два приложения

- **Пациент** — `http://localhost:8000/`: PWA, ставится на главный экран.
  **APK уже собран:** `tablets-patient-debug.apk` (телефон в WiFi, backend на
  `192.168.10.4:8000`) и `tablets-patient-debug-emulator.apk` (эмулятор).
  Сменить адрес и пересобрать: `python scripts/set_apk_url.py http://IP:8000`
  затем `.\scripts\build_apk.ps1`. Подробности — `apk/README.md`.
- **Опекун** — `http://localhost:8000/guardian/`: вход для guardian / staff / org_admin,
  режим `single` или `corporate` определяется сервером.
- Токены хранятся раздельно (`token_patient`, `token_guardian`) — можно быть
  авторизованным в двух сайтах одновременно.
- **Авторизация и база аккаунтов:** JWT в httpOnly-cookie + refresh-ротация.
  Полная регистрация (email, пароль, имя, фамилия) в локальной SQLite-базе —
  `POST /auth/register`, подтверждение email ссылкой, профиль `GET/PATCH /account`,
  блокировка после 5 неверных паролей. Быстрый вход по ссылке — `/auth/signup`.
  Бесплатно, без SMS. Дополнительно подключён **вход через Google** (бесплатный
  OAuth-клиент в проекте `tablets-kz`, демо-режим Testing) — `docs/AUTH.md`.

Подробности: `web/DEPLOY.md`.

## Распознавание типов таблеток и мимики

- **Тип таблетки** — эвристика по цвету и форме (`white_round`, `red_capsule`, ...).
  В дозе можно задать `expected_pill_type`; при подмене → `SUSPICIOUS / PILL_TYPE_MISMATCH`.
  Апгрейд до few-shot на ePillID (ResNet18 + косинусная близость) описан в `docs/AI.md`.
- **Мимика** — MediaPipe blendshapes дают 4 признака имитации: напряжение лица,
  сжатые губы, асимметричная улыбка, отвод взгляда. Каждый → отдельная причина
  подозрения в FSM. Позитивные сигналы при этом не изменяются.
- Тесты: 44 (включая классификатор и мимику).

## Контракт API

Все эндпоинты, кроме `/auth/register`, `/auth/login` и `/health`, требуют
`Authorization: Bearer <token>`.

**Пользователи и режимы**

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/api/v1/auth/register` | регистрация (`role`: patient/guardian/staff/org_admin) |
| POST | `/api/v1/auth/login` | токен + актуальная роль |
| GET | `/api/v1/auth/me` | кто я сейчас |
| POST | `/api/v1/organizations` | создать организацию → автор становится `org_admin` |
| POST | `/api/v1/organizations/{id}/members` | добавить staff/guardian/patient (только admin) |
| GET | `/api/v1/organizations/{id}/patients` | пациенты организации (staff/guardian/admin) |
| POST | `/api/v1/links` | опекун (single) связывает себя с пациентом |
| POST | `/api/v1/devices` | привязать ESP32 к пациенту |

**Дозы и верификация**

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/api/v1/doses` | создать дозу (пациент — себе, опекун/staff — своему) |
| GET | `/api/v1/doses` | дозы, доступные актёру (после RBAC-фильтра) |
| POST | `/api/v1/doses/{id}/dispense` | команда в шину → виртуальная выдача → сессия |
| POST | `/api/v1/sessions` | открыть сессию вручную (камера) |
| POST | `/api/v1/sessions/{id}/events` | передать событие `E1..E5` |
| GET | `/api/v1/sessions/{id}` | текущий verdict |
| POST | `/api/v1/sessions/{id}/finalize` | закрыть окно и сохранить результат |

## Быстрый сценарий

```python
import httpx

api = httpx.Client(base_url="http://localhost:8000")
api.post("/api/v1/auth/register", json={"username": "ann", "password": "1234"})
tok = api.post("/api/v1/auth/login", json={"username": "ann", "password": "1234"}).json()
h = {"Authorization": f"Bearer {tok['token']}"}

dose = api.post("/api/v1/doses", json={}, headers=h).json()
session = api.post(f"/api/v1/doses/{dose['id']}/dispense", headers=h).json()

for name, ts in [("pill_in_hand", 0.4), ("hand_to_mouth", 1.1),
                 ("mouth_open", 1.3), ("swallow", 1.9), ("pill_gone", 2.2)]:
    api.post(f"/api/v1/sessions/{session['id']}/events",
             json={"type": name, "ts": ts}, headers=h)

print(api.post(f"/api/v1/sessions/{session['id']}/finalize", headers=h).json())
# {'verdict': 'taken', 'confidence': 0.99, 'reasons': [], ...}
```

**Роли:** `patient` видит только себя; `guardian` в одиночном режиме — ровно
одного своего пациента; в корпоративном — пациентов своей организации;
`staff` — своё отделение; `org_admin` — организацию целиком.

## Ссылки, из которых собрано

- Железо: https://github.com/sachinchakravarthy/smart-pill-dispenser
- Таблетки: https://github.com/usuyama/ePillID-benchmark , https://huggingface.co/datasets/Ultralytics/Medical-pills
- Руки/лицо: https://github.com/google-ai-edge/mediapipe
- Видео-действия: https://github.com/open-mmlab/mmaction2
- Глоток: https://github.com/BME-AI-Lab/Depth_Video_Data_Swallow_Classification_Dataset

Подробности — в `docs/ARCHITECTURE.md` и `datasets/README.md`.
