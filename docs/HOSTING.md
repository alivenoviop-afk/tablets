# Бесплатный постоянный адрес (Render)

## Почему не trycloudflare

Quick Tunnel (`*.trycloudflare.com`) бесплатный, но **временный**: URL меняется при
каждом перезапуске туннеля и не имеет SLA. Для постоянного адреса без домена —
Render free + приватный GitHub-репозиторий.

## Шаги

1. Создай **приватный** репозиторий на GitHub (например `tablets-adherence`).
   Приватность важна: публикация кода до патентной заявки может убить новизну.
2. В папке проекта:
   ```powershell
   git init
   git add .
   git commit -m "initial"
   git remote add origin https://github.com/<твой-логин>/tablets-adherence.git
   git push -u origin main
   ```
3. Зайди на https://render.com → **New → Web Service** → выбери репозиторий.
   Render сам прочитает `render.yaml` и `Dockerfile`.
4. В Render → Environment добавь секреты (из `.env`, но **не коммить `.env`**):
   - `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`
   - `GOOGLE_REDIRECT_URI=https://<service>.onrender.com/api/v1/auth/google/callback`
   - `GUARDIAN_FRONTEND_URL=https://<service>.onrender.com/guardian/`
   - `FRONTEND_BASE_URL=https://<service>.onrender.com`
   - `SMSC_LOGIN` / `SMSC_PASSWORD` — если включишь реальную SMTP-отправку
5. В Google Cloud Console → OAuth client `tablets-web` → добавь тот же
   `GOOGLE_REDIRECT_URI` в Authorized redirect URIs. Изменения применяются
   5 минут…несколько часов.
6. Пересобери APK под постоянный адрес:
   ```powershell
   python scripts/set_apk_url.py https://<service>.onrender.com
   .\scripts\build_apk.ps1
   ```

## Важное про данные

- Render free использует **временную файловую систему**: SQLite-файл в `./data/tablets.db`
  сохраняется между перезапусками сервиса, но **сбрасывается при редеплое**.
- Для реальной постоянной базы подключи бесплатный Postgres (Supabase free)
  и задай `DATABASE_URL=postgresql://...` в Environment Render.
- Бесплатный план Render **засыпает** после периода неактивности; первый запрос
  после сна может занять 30–60 секунд. Платный план убирает это.

## Проверка после деплоя

```
GET https://<service>.onrender.com/api/v1/health → 200
GET https://<service>.onrender.com/guardian/      → 200
```

---

# Работа с Quick Tunnel (текущий режим)

Если Render пока не подключён, приложение живёт за `*.trycloudflare.com`.

## Ротация адреса одной командой

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\rotate_tunnel.ps1
# только туннель и .env, без пересборки APK:
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\rotate_tunnel.ps1 -SkipApk
```

Скрипт сам гасит старый туннель и backend, поднимает новый, вычитывает его URL,
обновляет 3 строки в `.env`, перезапускает backend и пересобирает APK.
В конце он печатает **redirect URI, который нужно вставить вручную** — это единственный
неручной шаг:

```
Google Cloud Console → клиент tablets-web → Authorized redirect URIs
https://console.cloud.google.com/auth/clients?project=tablets-kz
```

Пока redirect не добавлен, вход через Google на новом адресе вернёт ошибку.

### Если туннель отдаёт 530 или «no recent network activity»

Скрипт запускает cloudflared с `--protocol http2`: на many-провайдерах QUIC (UDP)
постоянно обрывается, из-за чего туннель отдаёт `Error 1033` / `530`.
Если и HTTP/2 не помогает — сеть до edge (`*.argotunnel.com:7844`) нестабильна,
перезапусти ротацию через пару минут.

## Бэкап базы

```powershell
python scripts/backup_db.py            # копия в backups/, атомарно при живой записи
python scripts/backup_db.py --keep 14  # хранить только последние 14 копий
```

Восстановление: остановить backend, заменить `tablets.db` на копию, запустить снова.

## Web Push (напоминания в фоне)

Ключи VAPID лежат в `.env` (`VAPID_PRIVATE_KEY`, `VAPID_PUBLIC_KEY`) — их нужно
перенести в Render Environment, иначе подписка вернёт 503.

- `PUSH_LEAD_MINUTES` — за сколько минут до приёма слать уведомление (по умолчанию 5).
- Уведомления уходят с закрытой вкладки; локальные таймеры остаются запасным вариантом.
- Ротация адреса ломает подписки: уведомления привязаны к origin, после смены URL
  нужно нажать кнопку уведомлений заново.
