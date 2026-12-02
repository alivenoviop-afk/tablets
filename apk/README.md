# APK пациента (Android-обёртка PWA)

Capacitor собирает APK, внутри которого открывается сайт пациента. Опекун остаётся на сайте `/guardian/`.

## Что нужно

- **JDK 21** (Temurin) — Capacitor 7 требует Java 21, на 17 сборка падает с `invalid source release: 21`
- Android SDK: `platform-tools`, `platforms;android-35`, `build-tools;35.0.0`
- Node.js + npm

SDK и JDK уже установлены, повторно запускать `setup_android_sdk.ps1` не нужно.

## Шаги

```powershell
cd apk
npm install

# 1. указать адрес backend'а (эмулятор: 10.0.2.2, телефон в LAN: IP компа, продакшн: HTTPS)
cd ..
python scripts/set_apk_url.py http://10.0.2.2:8000
cd apk

# 2. создать android-проект (один раз)
npx cap add android

# 3. синхронизировать и собрать debug APK
npm run build
```

Готовые APK в корне проекта:

| Файл | Адрес backend'а | Где работать |
|---|---|---|
| `tablets-patient-debug.apk` | `http://192.168.10.4:8000` | реальный телефон в той же WiFi |
| `tablets-patient-debug-emulator.apk` | `http://10.0.2.2:8000` | Android-эмулятор |

Проверить: `python scripts/check_apk.py`

## Установка

```powershell
adb install apk\android\app\build\outputs\apk\debug\app-debug.apk
```

Если телефон в той же WiFi-сети, укажи LAN-IP вместо `10.0.2.2`:
`python scripts/set_apk_url.py http://192.168.1.10:8000`, затем `npm run build`.

## Важно

- Для публичной версии нужен HTTPS — иначе Android блокирует открытый HTTP.
- Сайт пациента уже содержит service worker и manifest, поэтому тот же код работает как PWA «на главный экран» без APK.
- Опекунский сайт не входит в APK: `https://<домен>/guardian/`.
