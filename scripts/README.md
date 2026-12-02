# Вспомогательные скрипты

| Файл | Назначение |
|---|---|
| `start.bat` | поднять backend + оба сайта на `0.0.0.0:8000` |
| `smoke_http.py` | сквозная проверка «вход → доза → вердикт» по реальному HTTP |
| `check_sites.py` | проверить, что оба сайта и PWA-ресурсы отдают 200 |
| `set_apk_url.py` | задать backend-URL внутри APK пациента |
| `setup_android_sdk.ps1` | один раз поставить Android SDK (после JDK 17) |
| `build_apk.ps1` | синхронизировать сайт и собрать `tablets-patient-debug.apk` (нужен JDK 21) |
| `check_apk.py` | показать размер и вшитый backend-URL собранных APK |
