from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

# Секреты, которые нельзя использовать вне демо-режима.
# Если прод-конфиг ушёл с дефолтом — подделать токен может кто угодно.
WEAK_SECRETS = {
    "CHANGE-ME-access-secret",
    "CHANGE-ME-refresh-secret",
    "dev-access-secret-change-in-production",
    "dev-refresh-secret-change-in-production",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "dev"
    log_level: str = "INFO"
    database_url: str = "sqlite:///./tablets.db"

    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    mqtt_topic_prefix: str = "tablets"
    device_id: str = "dev-001"

    # --- аутентификация ---
    auth_mode: str = "demo"          # demo | google
    jwt_secret: str = "CHANGE-ME-access-secret"
    jwt_refresh_secret: str = "CHANGE-ME-refresh-secret"
    access_ttl_min: int = 30
    refresh_ttl_days: int = 14
    cookie_secure: bool = False      # True только на HTTPS

    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/api/v1/auth/google/callback"
    guardian_frontend_url: str = "http://localhost:8000/guardian/"

    # --- вход по ссылке из email (бесплатно, без Google Cloud) ---
    magic_demo: bool = True          # True — ссылка возвращается в ответе API
    magic_ttl_min: int = 15
    frontend_base_url: str = "http://localhost:8000"
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    magic_from: str = "noreply@example.com"
    invite_ttl_days: int = 7

    # Ограничение частоты запросов (False только в тестах: у TestClient один IP)
    rate_limit_enabled: bool = True

    # --- Web Push (VAPID) ---
    vapid_private_key: str = ""
    vapid_public_key: str = ""
    # За сколько минут до приёма слать push; 0 — пуш выключен
    push_lead_minutes: int = 5


    def validate_security(self) -> None:
        """Отказ запускаться, если прод-конфиг небезопасен.

        Демо-режим разрешает дефолты (тесты и локальная разработка),
        всё остальное обязано иметь свои секреты.
        """
        if self.auth_mode == "demo":
            return
        problems = []
        if self.jwt_secret in WEAK_SECRETS or len(self.jwt_secret) < 32:
            problems.append("JWT_SECRET")
        if self.jwt_refresh_secret in WEAK_SECRETS or len(self.jwt_refresh_secret) < 32:
            problems.append("JWT_REFRESH_SECRET")
        if not self.google_client_id or not self.google_client_secret:
            problems.append("GOOGLE_CLIENT_ID/SECRET")
        if problems:
            raise RuntimeError(
                "Небезопасный конфиг, запуск отклонён: "
                + ", ".join(problems)
                + ". Задайте свои значения в .env (см. docs/HOSTING.md)."
            )

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_user and self.smtp_password)


@lru_cache
def get_settings() -> Settings:
    return Settings()
