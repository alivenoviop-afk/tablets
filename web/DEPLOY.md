# Развёртывание: пациент (APK/PWA) + опекун (сайт)

## Локально

```powershell
.\start.bat
```

- **Пациент:** http://localhost:8000/ — установить «На главный экран» (PWA).
- **Опекун:** http://localhost:8000/guardian/ — вход для guardian / staff / org_admin.
- **API:** http://localhost:8000/docs

Оба сайта используют один backend и одну БД, но **разные токены в localStorage**
(`token_patient` и `token_guardian`) — можно быть одновременно авторизованным в двух.

## Docker

```powershell
docker compose up --build
```

Backend раздаёт оба сайта статикой, порт 8000 наружу.

## Публикация (нужен HTTPS-домен)

1. Выделить домен, например `tablets.example.com`.
2. Поставить nginx перед uvicorn:

```nginx
server {
    listen 443 ssl;
    server_name tablets.example.com;
    ssl_certificate     /etc/letsencrypt/live/tablets.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/tablets.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
    }
}
```

3. `sw.js` и `manifest.json` уже готовы — PWA будет установимой.

## APK для пациента

Настоящий APK собирается одним из двух способов:

| Способ | Что нужно | Итог |
|---|---|---|
| **PWABuilder** (быстро) | публичный HTTPS-адрес PWA | APK-обёртка (Trusted Web Activity), загружается в Play Store |
| **Android SDK + WebView** | JDK + Android SDK (~1–2 ГБ), Gradle | нативный APK с WebView, без публикации PWA |

Локально в текущем окружении нет Android SDK / Flutter / Gradle — поэтому
сначала делается публичный HTTPS, затем PWABuilder собирает APK за 5 минут.

Ссылка: https://www.pwabuilder.com/ — ввести `https://tablets.example.com/`,
выбрать Android → Package → скачать APK.

## Важно

- Видео пациента обрабатывается на устройстве, на сервер идут только события и клип 1–3 с.
- Данные опекуна защищены RBAC: пациент видит себя, guardian-single — одного пациента,
  corporate — только свою организацию.
