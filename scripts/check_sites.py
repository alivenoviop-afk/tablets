"""Проверка, что оба сайта и PWA-ресурсы раздаются backend'ом."""

import time

import httpx

BASE = "http://127.0.0.1:8000"

for _ in range(20):
    try:
        httpx.get(BASE + "/api/v1/health", timeout=2)
        break
    except Exception:
        time.sleep(0.5)

for path in [
    "/",
    "/guardian/",
    "/app.js",
    "/style.css",
    "/sw.js",
    "/manifest.json",
    "/icons/icon-192.png",
    "/icons/icon-512.png",
    "/DEPLOY.md",
]:
    response = httpx.get(BASE + path, timeout=5)
    print(f"{path:26} {response.status_code} {response.headers.get('content-type')}")

patient = httpx.get(BASE + "/").text
guardian = httpx.get(BASE + "/guardian/").text
print("patient APP_MODE:", 'APP_MODE = "patient"' in patient)
print("guardian APP_MODE:", 'APP_MODE = "guardian"' in guardian)
print("patient registers sw:", "/sw.js" in patient)
