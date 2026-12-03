import os
import uuid

# Тесты не должны писать в рабочую базу: подменяем DATABASE_URL ДО импорта
# приложения, иначе движок уже привяжется к tablets.db (env > .env).
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_tablets.db")

import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.main import app


@pytest.fixture(autouse=True)
def _force_demo_auth():
    """Тесты не должны зависеть от боевых ключей Google в .env."""
    settings = get_settings()
    previous = (
        settings.auth_mode,
        settings.cookie_secure,
        settings.magic_demo,
        settings.rate_limit_enabled,
    )
    settings.auth_mode = "demo"
    settings.cookie_secure = False  # TestClient работает по http
    settings.magic_demo = True      # ссылка входа возвращается в ответе
    settings.rate_limit_enabled = False  # у TestClient один IP на всех
    yield
    (
        settings.auth_mode,
        settings.cookie_secure,
        settings.magic_demo,
        settings.rate_limit_enabled,
    ) = previous


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def make_user(client):
    """Зарегистрировать пользователя и вернуть токен + заголовки."""

    def _make(role: str = "patient", prefix: str = "u") -> dict:
        username = f"{prefix}-{uuid.uuid4().hex[:8]}"
        password = "pass-1234"
        response = client.post(
            "/api/v1/auth/register",
            json={
                "username": username,
                "password": password,
                "role": role,
                "email": f"{username}@example.com",
                "first_name": "Тест",
                "last_name": "Пользователь",
            },
        )
        assert response.status_code == 201, response.text

        response = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        data["headers"] = {"Authorization": f"Bearer {data['token']}"}
        return data

    return _make
