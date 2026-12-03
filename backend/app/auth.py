"""Аутентификация «как у адекватных сервисов».

- access JWT (30 мин) и refresh JWT (14 дней) в httpOnly-cookie;
- refresh-токены хранятся хэшами в БД и ротируются;
- Google OAuth 2.0 с проверкой `state`; при AUTH_MODE=demo — локальный
  демо-провайдер, чтобы проверять сценарий без ключей Google.

Bearer-токен по-прежнему принимается — его использует мобильное приложение.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import Depends, Header, HTTPException, Request, Response
from sqlalchemy.orm import Session

from .config import get_settings
from .db import Membership, Organization, RefreshToken, User, get_db
from .rbac import Actor, load_actor

settings = get_settings()
log = logging.getLogger(__name__)
_SALT = b"tablets-mvp-salt"


# ---------- пароли (для служебных аккаунтов) ----------

def hash_password(password: str) -> str:
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), _SALT, 100_000)
    return f"pbkdf2${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    _, _, expected = stored.partition("$")
    return hmac.compare_digest(hash_password(password).partition("$")[2], expected)


# ---------- JWT ----------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _encode(user_id: str, token_type: str, secret: str, delta: timedelta) -> str:
    now = _now()
    payload = {
        "sub": user_id,
        "type": token_type,
        "iat": now,
        "exp": now + delta,
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def make_access_token(user_id: str) -> str:
    return _encode(
        user_id, "access", settings.jwt_secret,
        timedelta(minutes=settings.access_ttl_min),
    )


def make_refresh_token(user_id: str) -> str:
    return _encode(
        user_id, "refresh", settings.jwt_refresh_secret,
        timedelta(days=settings.refresh_ttl_days),
    )


def decode_token(token: str, expected_type: str) -> str:
    secret = (
        settings.jwt_secret if expected_type == "access"
        else settings.jwt_refresh_secret
    )
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "Неверный или истёкший токен") from exc
    if payload.get("type") != expected_type:
        raise HTTPException(401, "Не тот тип токена")
    return str(payload["sub"])


def issue_token(actor: Actor) -> str:
    """Обратная совместимость: доступен токен для Bearer-клиентов и тестов."""
    return make_access_token(actor.user_id)


def refresh_actor(db: Session, user_id: str) -> None:
    """Роли всегда перечитываются из БД — кэш токенов больше не нужен."""


def clear_tokens() -> None:
    """Обратная совместимость с прежним in-memory хранилищем."""


def hash_refresh(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token_pair(db: Session, user_id: str) -> tuple[str, str]:
    access = make_access_token(user_id)
    refresh = make_refresh_token(user_id)
    expires = _now() + timedelta(days=settings.refresh_ttl_days)
    db.add(
        RefreshToken(
            user_id=user_id,
            token_hash=hash_refresh(refresh),
            expires_at=expires.replace(tzinfo=None),
        )
    )
    db.commit()
    return access, refresh


def rotate_refresh(db: Session, token: str) -> tuple[str, str]:
    """Ротация refresh-токена.

    Атомарный UPDATE с проверкой rowcount: из двух конкурентных запросов
    с одним токеном пройдёт ровно один, второй получит 401. Иначе оба
    выпускают валидные пары и украденный токен остаётся рабочим.
    """
    user_id = decode_token(token, "refresh")
    now = _now().replace(tzinfo=None)
    updated = (
        db.query(RefreshToken)
        .filter(
            RefreshToken.token_hash == hash_refresh(token),
            RefreshToken.revoked == 0,
            RefreshToken.expires_at >= now,
        )
        .update({"revoked": 1}, synchronize_session=False)
    )
    db.commit()
    if not updated:
        raise HTTPException(401, "Refresh-токен недействителен")
    return issue_token_pair(db, user_id)


def revoke_refresh(db: Session, token: str | None) -> None:
    if not token:
        return
    db.query(RefreshToken).filter(
        RefreshToken.token_hash == hash_refresh(token), RefreshToken.revoked == 0
    ).update({"revoked": 1}, synchronize_session=False)
    db.commit()


def set_auth_cookies(response: Response, access: str, refresh: str) -> None:
    response.set_cookie(
        "access_token", access,
        max_age=settings.access_ttl_min * 60,
        httponly=True, secure=settings.cookie_secure, samesite="lax", path="/",
    )
    response.set_cookie(
        "refresh_token", refresh,
        max_age=settings.refresh_ttl_days * 86400,
        httponly=True, secure=settings.cookie_secure, samesite="lax",
        path="/api/v1/auth",
    )


def clear_auth_cookies(response: Response) -> None:
    response.delete_cookie("access_token", path="/")
    response.delete_cookie("refresh_token", path="/api/v1/auth")


def get_actor(
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Actor:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    elif request.cookies.get("access_token"):
        token = request.cookies["access_token"]
    if not token:
        raise HTTPException(401, "Требуется авторизация")

    user_id = decode_token(token, "access")
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(401, "Пользователь не найден")
    return load_actor(
        db,
        user.id,
        user.username,
        preferred_role=request.query_params.get("role"),
    )


# ---------- Google OAuth ----------

def make_oauth_state(extra: dict | None = None) -> str:
    now = int(time.time())
    payload = {"nonce": uuid.uuid4().hex, "iat": now, "exp": now + 600}
    if extra:
        payload.update({k: v for k, v in extra.items() if v is not None})
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    signature = hmac.new(settings.jwt_secret.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}.{signature}"


def read_oauth_state(state: str) -> dict | None:
    try:
        raw, signature = state.split(".", 1)
    except (ValueError, AttributeError):
        return None
    expected = hmac.new(settings.jwt_secret.encode(), raw.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except Exception:  # noqa: BLE001
        return None
    if float(payload.get("exp", 0)) <= time.time():
        return None
    return payload


def verify_oauth_state(state: str) -> bool:
    return read_oauth_state(state) is not None


def google_auth_url(state: str) -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "access_type": "online",
        "prompt": "select_account",
    }
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)


async def fetch_google_userinfo(code: str) -> dict:
    async with httpx.AsyncClient(timeout=15) as client:
        try:
            token_response = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret,
                    "redirect_uri": settings.google_redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
        except httpx.HTTPError as exc:
            # Сетевой сбой (getaddrinfo failed и т.п.) иначе превращался в 500.
            log.exception("Google недоступен при обмене кода")
            raise HTTPException(
                502, "Сервер не может связаться с Google. Попробуйте позже."
            ) from exc

        if token_response.status_code >= 400:
            raise HTTPException(502, "Не удалось обменять код Google на токен")
        # Ответ может быть не JSON или без access_token — тогда был KeyError → 500.
        try:
            access = token_response.json().get("access_token")
        except ValueError:
            access = None
        if not access:
            log.exception("Google вернул ответ без access_token: %s", token_response.text[:200])
            raise HTTPException(502, "Не удалось обменять код Google на токен")

        try:
            info_response = await client.get(
                "https://www.googleapis.com/oauth2/v3/userinfo",
                headers={"Authorization": f"Bearer {access}"},
            )
        except httpx.HTTPError as exc:
            log.exception("Google недоступен при запросе профиля")
            raise HTTPException(
                502, "Сервер не может связаться с Google. Попробуйте позже."
            ) from exc

        if info_response.status_code >= 400:
            raise HTTPException(502, "Не удалось получить профиль Google")
        try:
            return info_response.json()
        except ValueError:
            raise HTTPException(502, "Некорректный ответ профиля Google") from None


def google_user_or_create(
    db: Session,
    info: dict,
    role: str = "guardian",
    org_name: str | None = None,
) -> User:
    sub = info.get("sub")
    email = info.get("email")
    if not sub or not email:
        raise HTTPException(400, "Google не вернул sub/email")

    user = db.query(User).filter(User.google_sub == sub).first()
    if user is None:
        user = db.query(User).filter(User.email == email).first()
    if user is None:
        base = email.split("@")[0].replace(".", "_")[:40]
        username = base
        suffix = 1
        while db.query(User).filter(User.username == username).first():
            suffix += 1
            username = f"{base}_{suffix}"
        user = User(
            id=str(uuid.uuid4()),
            username=username,
            password_hash=hash_password(uuid.uuid4().hex),
            email=email,
            google_sub=sub,
            display_name=info.get("name", ""),
        )
        db.add(user)
        if role == "org_admin":
            org = Organization(
                id=str(uuid.uuid4()),
                name=(org_name or "").strip() or info.get("name") or f"{username} clinic",
            )
            db.add(org)
            db.add(Membership(user_id=user.id, org_id=org.id, role="org_admin"))
        else:
            db.add(Membership(user_id=user.id, org_id=None, role=role))
    else:
        user.google_sub = sub
        user.email = email
        # тот же Google-аккаунт может прийти и как опекун, и как пациент —
        # добавляем роль, если её ещё нет, чтобы сайт мог выбрать нужную
        has_role = db.query(Membership).filter(
            Membership.user_id == user.id, Membership.role == role
        ).first()
        if has_role is None:
            if role == "org_admin":
                org = Organization(
                    id=str(uuid.uuid4()),
                    name=(org_name or "").strip() or info.get("name") or f"{user.username} clinic",
                )
                db.add(org)
                db.add(Membership(user_id=user.id, org_id=org.id, role="org_admin"))
            else:
                db.add(Membership(user_id=user.id, org_id=None, role=role))
    db.commit()
    return user
