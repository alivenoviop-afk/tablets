"""Проверка полной регистрации и базы аккаунтов на живом сервере."""

import uuid
from urllib.parse import urlsplit

import httpx

api = httpx.Client(base_url="http://127.0.0.1:8000", timeout=10)
email = f"real-{uuid.uuid4().hex[:8]}@example.com"

registered = api.post(
    "/api/v1/auth/register",
    json={
        "username": "real" + uuid.uuid4().hex[:6],
        "password": "strong-pass-123",
        "email": email,
        "first_name": "Анна",
        "last_name": "Иванова",
        "role": "guardian",
    },
)
print("register:", registered.status_code, registered.json())
registered.raise_for_status()

parts = urlsplit(registered.json()["demo_link"])
confirmed = api.get(parts.path + "?" + parts.query, follow_redirects=False)
print("confirm email:", confirmed.status_code)

account = api.get("/api/v1/account").json()
print("account:", {k: account[k] for k in (
    "email", "first_name", "last_name", "email_verified", "is_active", "role"
)})

api.post("/api/v1/auth/logout")
login = api.post(
    "/api/v1/auth/login",
    json={"username": account["username"], "password": "strong-pass-123"},
)
print("login:", login.status_code, "email_verified:", login.json()["email_verified"])
print("last_login_at:", api.get("/api/v1/account").json()["last_login_at"])

duplicate = api.post(
    "/api/v1/auth/register",
    json={
        "username": "another" + uuid.uuid4().hex[:6],
        "password": "strong-pass-123",
        "email": email,
        "role": "guardian",
    },
)
print("duplicate email:", duplicate.status_code)
