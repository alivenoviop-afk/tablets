from __future__ import annotations

import asyncio
import bisect
import hashlib
import json
import logging
import os
import re
import secrets
import smtplib
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import or_
from sqlalchemy.orm import Session

from .auth import (
    check_password,
    clear_auth_cookies,
    fetch_google_userinfo,
    get_actor,
    google_auth_url,
    google_user_or_create,
    hash_password,
    issue_token_pair,
    make_oauth_state,
    read_oauth_state,
    refresh_actor,
    revoke_refresh,
    rotate_refresh,
    set_auth_cookies,
)
from .bus import BusUnavailable, InMemoryBus
from .config import get_settings
from .db import (
    AuditLog,
    Device,
    Dose,
    GuardianPatient,
    InviteLink,
    MagicLink,
    Medication,
    Membership,
    Organization,
    PushSubscription,
    RefreshToken,
    SessionEvent,
    SessionLocal,
    User,
    VerificationSession,
    get_db,
    init_db,
)
from .pipeline.fsm import DecisionConfig, DecisionEngine
from .pipeline.session import VerificationSession as FramePipeline
from .rbac import (
    Actor,
    Role,
    can_manage_org,
    can_manage_patient,
    can_view_org,
    can_view_patient,
    ensure,
    load_actor,
    usernames_for,
    visible_patients,
)
from .schemas import (
    AccountOut,
    AccountUpdate,
    DemoLoginIn,
    DeviceCreate,
    DeviceOut,
    DoseCreate,
    DoseOut,
    EmailStartIn,
    EmailStartOut,
    EventIn,
    FrameIn,
    FrameOut,
    GoogleStartOut,
    HealthOut,
    LinkCreate,
    LoginIn,
    MedicationIn,
    MedicationOut,
    OccurrenceOut,
    OrgCreate,
    OrgMemberAdd,
    OrgMemberOut,
    OrgOut,
    PatientInviteIn,
    PatientInviteOut,
    PatientProfileOut,
    PushStatusOut,
    PushSubscribeIn,
    RegisterOut,
    SessionCreate,
    SessionOut,
    SignupIn,
    TokenOut,
    UserCreate,
)
from .services import SessionOpener, VirtualDispenser, command_topic

log = logging.getLogger(__name__)
settings = get_settings()

BUS = InMemoryBus()
VIRTUAL_DISPENSER = VirtualDispenser(BUS)
SESSION_OPENER = SessionOpener()

# Движки активных сессий; восстанавливаются из SessionEvent после перезапуска.
ENGINES: dict[str, DecisionEngine] = {}
# Кадровые пайплайны (камера) — по одному на сессию.
FRAME_PIPELINE: dict[str, FramePipeline] = {}
# Одноразовые state для OAuth. Ограничиваем размер: неиспользованные state
# копились бы бесконечно при каждом обновлении страницы входа.
OAUTH_STATES: set[str] = set()
OAUTH_STATES_LIMIT = 1000

# Незавершённые сессии копятся в ENGINES/FRAME_PIPELINE — чистим неактивные.
SESSION_TTL = timedelta(hours=24)
# Ключ сессии → последняя активность (DecisionEngine не хранит время сам).
SESSION_SEEN: dict[str, datetime] = {}


def _touch_session(session_id: str) -> None:
    SESSION_SEEN[session_id] = _utcnow()


def _bounded_add(collection: set, value: str, limit: int = OAUTH_STATES_LIMIT) -> None:
    collection.add(value)
    if len(collection) > limit:
        # set в Python сохраняет порядок вставки — выкидываем самые старые.
        for stale in list(collection)[: len(collection) - limit]:
            collection.discard(stale)


def _sweep_stale_sessions() -> None:
    """Убирает сессии, которые никто не закрыл (закрытая вкладка и т.п.)."""
    cutoff = _utcnow() - SESSION_TTL
    stale = [sid for sid, seen in SESSION_SEEN.items() if seen < cutoff]
    stale += [sid for sid in ENGINES if sid not in SESSION_SEEN]
    stale += [sid for sid in FRAME_PIPELINE if sid not in SESSION_SEEN]
    for sid in set(stale):
        ENGINES.pop(sid, None)
        FRAME_PIPELINE.pop(sid, None)
        SESSION_SEEN.pop(sid, None)
    if stale:
        log.info("Убрано %d брошенных сессий", len(set(stale)))


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.validate_security()
    # log_level раньше ни на что не влиял — теперь задаёт уровень по-настоящему.
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    init_db()
    BUS.subscribe(f"{settings.mqtt_topic_prefix}/dose/+/command", VIRTUAL_DISPENSER.handle)
    BUS.subscribe(f"{settings.mqtt_topic_prefix}/dose/+/event", SESSION_OPENER.handle)
    log.info("Backend готов (env=%s, шина in-memory)", settings.app_env)
    push_task = None
    if _push_ready():
        push_task = asyncio.create_task(_push_scheduler())
        log.info("Web Push включён (за %d мин до приёма)", settings.push_lead_minutes)
    yield
    if push_task:
        push_task.cancel()
    ENGINES.clear()
    FRAME_PIPELINE.clear()
    BUS.reset()


app = FastAPI(title="Tablets adherence API", version="0.2.0", lifespan=lifespan)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _audit(db: Session, actor_id: str, action: str, subject: str | None = None) -> None:
    db.add(AuditLog(actor_id=actor_id, action=action, subject=subject))


# ---------- ограничение частоты запросов ----------

class RateLimiter:
    """Скользящее окно в памяти: достаточно для одного процесса.

    Защищает /auth/* от перебора и спама magic-link без внешних зависимостей.
    """

    def __init__(self) -> None:
        self._hits: dict[str, list[float]] = {}

    def check(self, key: str, limit: int, window_sec: int) -> None:
        if not settings.rate_limit_enabled:
            return
        now = time.monotonic()
        bucket = self._hits.setdefault(key, [])
        bucket[:] = [t for t in bucket if now - t < window_sec]
        if len(bucket) >= limit:
            raise HTTPException(429, "Слишком много запросов. Повторите позже.")
        bucket.append(now)
        if len(self._hits) > 10_000:  # не даём таблице расти бесконечно
            self._hits.clear()


LIMITER = RateLimiter()


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _magic_hash(token: str) -> str:
    digest = hashlib.sha256(f"{token}:{settings.jwt_secret}".encode())
    return digest.hexdigest()


def _invite_hash(token: str) -> str:
    digest = hashlib.sha256(f"invite:{token}:{settings.jwt_secret}".encode())
    return digest.hexdigest()


def _create_invite(db: Session, patient_id: str, guardian_id: str) -> tuple[str, datetime]:
    token = secrets.token_urlsafe(32)
    expires = _utcnow() + timedelta(days=settings.invite_ttl_days)
    db.add(
        InviteLink(
            patient_id=patient_id,
            guardian_id=guardian_id,
            token_hash=_invite_hash(token),
            expires_at=expires,
        )
    )
    return f"{settings.frontend_base_url}/api/v1/invite/{token}", expires


def _send_magic_email(email: str, link: str) -> str | None:
    """Демо возвращает ссылку, бой отправляет её по SMTP."""
    if settings.magic_demo:
        log.info("[DEMO MAGIC LINK] %s: %s", email, link)
        return link

    if not settings.smtp_configured:
        # Без SMTP ссылку нельзя ни вернуть (это дыра), ни отправить.
        raise HTTPException(
            503,
            "Вход по ссылке недоступен: не настроен SMTP. "
            "Войдите через Google.",
        )

    message = EmailMessage()
    message["Subject"] = "Ссылка для входа в «Контроль приёма»"
    message["From"] = settings.magic_from
    message["To"] = email
    message.set_content(
        f"Войдите по ссылке:\n{link}\n\n"
        f"Ссылка действует {settings.magic_ttl_min} минут и только для одного входа."
    )
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
            server.starttls()
            server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        # Ссылка уже записана в БД — не роняем запрос, но и не выдаём её.
        log.exception("Не удалось отправить magic-link на %s", email)
        raise HTTPException(502, "Не удалось отправить письмо. Попробуйте позже.") from exc
    return None



def _get_engine(
    session_id: str,
    db: Session,
    expected_pill_type: str | None = None,
) -> DecisionEngine:
    if session_id in ENGINES:
        _touch_session(session_id)
        return ENGINES[session_id]
    stored = (
        db.query(SessionEvent)
        .filter(SessionEvent.session_id == session_id)
        .order_by(SessionEvent.id)
        .all()
    )
    if db.get(VerificationSession, session_id) is None:
        raise HTTPException(404, "Сессия не найдена")
    restored = DecisionEngine(
        DecisionConfig(expected_pill_type=expected_pill_type)
    )
    for ev in stored:
        restored.ingest(ev.type, ev.ts, **(ev.payload or {}))
    ENGINES[session_id] = restored
    _touch_session(session_id)
    return restored


def _session_out(row: VerificationSession) -> SessionOut:
    return SessionOut(
        id=row.id,
        dose_id=row.dose_id,
        status=row.status,
        verdict=row.verdict,
        confidence=row.confidence,
        reasons=row.reasons or [],
        started_at=row.started_at,
        ended_at=row.ended_at,
    )


def _dose_or_404(db: Session, dose_id: str) -> Dose:
    dose = db.get(Dose, dose_id)
    ensure(dose is not None, "Доза не найдена", 404)
    return dose


def _session_scope(db: Session, actor: Actor, session_id: str) -> VerificationSession:
    row = db.get(VerificationSession, session_id)
    ensure(row is not None, "Сессия не найдена", 404)
    dose = db.get(Dose, row.dose_id)
    ensure(dose is not None, "Доза не найдена", 404)
    ensure(can_view_patient(db, actor, dose.patient_id), "Нет доступа к этой сессии")
    return row


# ---------- health ----------

_last_sweep = 0.0


def _health_payload(db: Session) -> HealthOut:
    # Чистка брошенных сессий — раз в минуту, чтобы не на каждом пинге.
    global _last_sweep
    now = time.monotonic()
    if now - _last_sweep > 60:
        _last_sweep = now
        _sweep_stale_sessions()
    return HealthOut(
        status="ok",
        auth_mode=settings.auth_mode,
        device_id=settings.device_id,
        bus_connected=BUS.connected,
        offline_queue=VIRTUAL_DISPENSER.queue_size,
        active_sessions=len(ENGINES),
        users=db.query(User).count(),
        server_time=datetime.now().isoformat(timespec="seconds"),
        server_tz=os.environ.get("TZ", ""),
    )


@app.get("/api/v1/health", response_model=HealthOut)
def health(db: Session = Depends(get_db)):
    return _health_payload(db)


# Внешние мониторы пингуют голый /health — отдаём тот же ответ, без 404 в логах.
@app.get("/health", response_model=HealthOut, include_in_schema=False)
def health_alias(db: Session = Depends(get_db)):
    return _health_payload(db)


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    """Браузеры сами запрашивают /favicon.ico — ведём на иконку, без 404."""
    return RedirectResponse("/icons/icon-192.png", status_code=308)


# ---------- авторизация ----------

@app.post("/api/v1/auth/register", response_model=RegisterOut, status_code=201)
def register(body: UserCreate, request: Request, db: Session = Depends(get_db)):
    """Регистрация в локальной базе + ссылка на подтверждение email."""
    LIMITER.check(f"register:{_client_key(request)}", limit=10, window_sec=3600)
    if db.query(User).filter(User.username == body.username).first():
        raise HTTPException(409, "Имя пользователя занято")
    email = _validate_email(body.email)
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(409, "Этот email уже зарегистрирован")

    display = f"{body.first_name} {body.last_name}".strip() or body.username
    user = User(
        id=str(uuid.uuid4()),
        username=body.username,
        password_hash=hash_password(body.password),
        email=email,
        display_name=display,
        first_name=body.first_name,
        last_name=body.last_name,
        email_verified=0,
        is_active=1,
    )
    db.add(user)
    if body.role is Role.ORG_ADMIN:
        # мульти-аккаунт: сразу создаём организацию и права администратора
        org = Organization(
            id=str(uuid.uuid4()),
            name=(body.org_name or "").strip() or f"{user.username} clinic",
        )
        db.add(org)
        db.add(Membership(user_id=user.id, org_id=org.id, role=Role.ORG_ADMIN.value))
    else:
        db.add(Membership(user_id=user.id, org_id=None, role=body.role.value))
    db.commit()
    _audit(db, user.id, "auth.register", email)
    db.commit()

    magic = _issue_magic(db, email, body.role.value)
    return RegisterOut(
        id=user.id,
        username=user.username,
        role=body.role,
        email=email,
        demo_link=magic.demo_link,
    )


@app.post("/api/v1/auth/login", response_model=TokenOut)
def login(body: LoginIn, response: Response, request: Request, db: Session = Depends(get_db)):
    LIMITER.check(f"login:{_client_key(request)}", limit=20, window_sec=300)
    user = db.query(User).filter(
        or_(User.username == body.username, User.email == body.username)
    ).first()
    if user is None:
        raise HTTPException(401, "Неверный логин или пароль")
    if not user.is_active:
        raise HTTPException(403, "Аккаунт деактивирован")

    # Серия неудач блокирует вход на 15 минут, а не навсегда — иначе
    # 5 запросами можно заблокировать ЛЮБОЙ аккаунт (DoS).
    now = _utcnow()
    series_started = user.failed_logins_at
    if (user.failed_logins or 0) >= 5:
        if series_started is None or now - series_started > _LOCKOUT:
            user.failed_logins = 0
            user.failed_logins_at = None
            db.commit()
        else:
            raise HTTPException(
                429,
                f"Слишком много неудачных попыток. "
                f"Повторите через {int((_LOCKOUT - (now - series_started)).total_seconds() // 60) + 1} мин",
            )

    if not check_password(body.password, user.password_hash):
        if not user.failed_logins_at or (user.failed_logins or 0) == 0:
            user.failed_logins_at = now
        user.failed_logins = (user.failed_logins or 0) + 1
        db.commit()
        raise HTTPException(401, "Неверный логин или пароль")

    user.failed_logins = 0
    user.failed_logins_at = None
    user.last_login_at = now
    db.commit()

    actor = load_actor(db, user.id, user.username)
    access, refresh = issue_token_pair(db, user.id)
    set_auth_cookies(response, access, refresh)
    return TokenOut(
        token=access,
        user_id=user.id,
        username=user.username,
        role=actor.role,
        org_id=actor.org_id,
        email=user.email,
        email_verified=bool(user.email_verified),
        display_name=user.display_name,
        patients=list(actor.patients),
    )


@app.post("/api/v1/auth/refresh")
def refresh_session(request: Request, response: Response, db: Session = Depends(get_db)):
    token = request.cookies.get("refresh_token")
    if not token:
        raise HTTPException(401, "Нет refresh-токена")
    access, new_refresh = rotate_refresh(db, token)
    set_auth_cookies(response, access, new_refresh)
    return {"status": "ok"}


@app.post("/api/v1/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    revoke_refresh(db, request.cookies.get("refresh_token"))
    clear_auth_cookies(response)
    return {"status": "ok"}


def _validate_email(raw: str) -> str:
    email = raw.strip().lower()
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(400, "Некорректный email")
    return email


_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,64}$")


def _validate_username(raw: str) -> str:
    username = raw.strip()
    if not _USERNAME_RE.match(username):
        raise HTTPException(
            400,
            "Имя пользователя: 3–64 символа, латиница, цифры, точка, дефис, подчёркивание",
        )
    return username


def _validate_birth_date(raw: str) -> str:
    """Пусто — очистить; иначе строгая дата ГГГГ-ММ-ДД без будущего и до 1900 г."""
    value = raw.strip()
    if not value:
        return ""
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise HTTPException(400, "Дата рождения — формат ГГГГ-ММ-ДД") from None
    if parsed > date.today():
        raise HTTPException(400, "Дата рождения не может быть в будущем")
    if parsed.year < 1900:
        raise HTTPException(400, "Дата рождения слишком старая")
    return parsed.isoformat()


def _username_for_email(db: Session, email: str) -> str:
    base = email.split("@")[0].replace(".", "_")[:40]
    username = base
    suffix = 1
    while db.query(User).filter(User.username == username).first():
        suffix += 1
        username = f"{base}_{suffix}"
    return username


def _issue_magic(db: Session, email: str, role: str) -> EmailStartOut:
    token = secrets.token_urlsafe(32)
    db.add(
        MagicLink(
            email=email,
            token_hash=_magic_hash(token),
            role=role,
            expires_at=_utcnow() + timedelta(minutes=settings.magic_ttl_min),
        )
    )
    db.commit()
    link = f"{settings.frontend_base_url}/api/v1/auth/email/callback?token={token}"
    return EmailStartOut(sent=True, demo_link=_send_magic_email(email, link))


@app.post("/api/v1/auth/email/start", response_model=EmailStartOut)
def email_start(body: EmailStartIn, request: Request, db: Session = Depends(get_db)):
    """Вход/регистрация: аккаунт создаётся сам при первом переходе по ссылке."""
    LIMITER.check(f"magic:{_client_key(request)}", limit=5, window_sec=900)
    return _issue_magic(db, _validate_email(body.email), body.role.value)


@app.post("/api/v1/auth/signup", response_model=EmailStartOut)
def signup(body: SignupIn, request: Request, db: Session = Depends(get_db)):
    """Явная саморегистрация: создать аккаунт в локальной БД и дать ссылку."""
    LIMITER.check(f"magic:{_client_key(request)}", limit=5, window_sec=900)
    email = _validate_email(body.email)
    user = db.query(User).filter(User.email == email).first()
    if user is None:
        user = User(
            id=str(uuid.uuid4()),
            username=_username_for_email(db, email),
            password_hash=hash_password(uuid.uuid4().hex),
            email=email,
            display_name=body.display_name,
        )
        db.add(user)
        if body.role is Role.ORG_ADMIN:
            org = Organization(
                id=str(uuid.uuid4()),
                name=(body.org_name or "").strip() or f"{user.username} clinic",
            )
            db.add(org)
            db.add(Membership(user_id=user.id, org_id=org.id, role=Role.ORG_ADMIN.value))
        else:
            db.add(Membership(user_id=user.id, org_id=None, role=body.role.value))
        _audit(db, user.id, "auth.signup", email)
        db.commit()
    return _issue_magic(db, email, body.role.value)


@app.get("/api/v1/auth/email/callback")
def email_callback(token: str, db: Session = Depends(get_db)):
    """Переход по ссылке из письма: создать сессию и увести на сайт."""
    row = (
        db.query(MagicLink)
        .filter(MagicLink.token_hash == _magic_hash(token), MagicLink.used == 0)
        .order_by(MagicLink.id.desc())
        .first()
    )
    if row is None or row.expires_at < _utcnow():
        raise HTTPException(400, "Ссылка недействительна или истекла")
    row.used = 1
    db.commit()

    email = row.email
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
            display_name="",
        )
        db.add(user)
        db.add(Membership(user_id=user.id, org_id=None, role=row.role or "guardian"))
        db.commit()

    user.email_verified = 1
    db.commit()

    access, refresh = issue_token_pair(db, user.id)
    _audit(db, user.id, "auth.magic_link", email)
    db.commit()
    target = (
        settings.frontend_base_url + "/"
        if row.role == "patient"
        else settings.guardian_frontend_url
    )
    response = RedirectResponse(target)
    set_auth_cookies(response, access, refresh)
    return response


@app.get("/api/v1/auth/google/start", response_model=GoogleStartOut)
def google_start(request: Request, role: str = "guardian", org_name: str | None = None):
    LIMITER.check(f"oauth:{_client_key(request)}", limit=30, window_sec=300)
    # Роль приходит из query-строки: без проверки мусорная строка
    # роняла бы 500 на Role(...), а `?role=org_admin` выдавал бы организацию.
    if role not in {r.value for r in Role}:
        raise HTTPException(400, "Неизвестная роль")
    state = make_oauth_state({"role": role, "org_name": org_name})
    _bounded_add(OAUTH_STATES, state)
    if settings.auth_mode != "google":
        # Локальный демо-провайдер: тот же сценарий, без ключей Google.
        params = urlencode(
            {
                "state": state,
                "email": f"{role}@demo.test",
                "name": "Демо-опекун" if role == "guardian" else role,
                "role": role,
            }
        )
        return GoogleStartOut(url=f"/api/v1/auth/google/demo?{params}", demo=True)
    return GoogleStartOut(url=google_auth_url(state), demo=False)


@app.get("/api/v1/auth/google/callback")
async def google_callback(code: str, state: str, db: Session = Depends(get_db)):
    payload = read_oauth_state(state)
    if state not in OAUTH_STATES or payload is None:
        raise HTTPException(400, "Неверный OAuth state")
    OAUTH_STATES.discard(state)
    info = await fetch_google_userinfo(code)
    user = google_user_or_create(
        db,
        info,
        payload.get("role", "guardian"),
        payload.get("org_name"),
    )
    access, refresh = issue_token_pair(db, user.id)
    target = (
        settings.frontend_base_url + "/"
        if payload.get("role") == "patient"
        else settings.guardian_frontend_url
    )
    response = RedirectResponse(target)
    set_auth_cookies(response, access, refresh)
    return response


@app.get("/api/v1/auth/google/demo")
def google_demo(
    state: str,
    email: str = "guardian@demo.test",
    name: str = "Демо-опекун",
    role: str = "guardian",
    db: Session = Depends(get_db),
):
    """Только AUTH_MODE=demo — имитирует возврат из Google."""
    if settings.auth_mode != "demo":
        raise HTTPException(404)
    payload = read_oauth_state(state)
    if state not in OAUTH_STATES or payload is None:
        raise HTTPException(400, "Неверный OAuth state")
    OAUTH_STATES.discard(state)

    role = payload.get("role", role)
    info = {"sub": f"demo-{email}", "email": email, "name": name}
    user = google_user_or_create(db, info, role, payload.get("org_name"))
    access, refresh = issue_token_pair(db, user.id)
    response = RedirectResponse(settings.guardian_frontend_url)
    set_auth_cookies(response, access, refresh)
    return response


def _demo_guardian(db: Session) -> User:
    user = (
        db.query(User)
        .filter(
            or_(
                User.username == "demo-guardian",
                User.email == "guardian@demo.test",
            )
        )
        .first()
    )
    if user is None:
        user = User(
            id=str(uuid.uuid4()),
            username="demo-guardian",
            password_hash=hash_password(uuid.uuid4().hex),
            email="guardian@demo.test",
            first_name="Демо",
            last_name="Опекун",
            display_name="Демо-опекун",
            email_verified=1,
            is_active=1,
        )
        db.add(user)
        db.commit()
        db.add(Membership(user_id=user.id, org_id=None, role=Role.GUARDIAN.value))
        db.commit()
    return user


def _demo_patient(db: Session, guardian: User) -> User:
    user = db.query(User).filter(User.username == "demo-patient").first()
    if user is None:
        user = User(
            id=str(uuid.uuid4()),
            username="demo-patient",
            password_hash=hash_password(uuid.uuid4().hex),
            email=None,
            first_name="Пётр",
            last_name="Демо",
            display_name="Пётр, 72 года",
            email_verified=0,
            is_active=1,
        )
        db.add(user)
        db.commit()  # сначала пользователь: без этого FK на users падает
        db.add(Membership(user_id=user.id, org_id=None, role=Role.PATIENT.value))
        db.add(
            GuardianPatient(
                guardian_id=guardian.id, patient_id=user.id, org_id=None
            )
        )
        # Демо-расписание: два лекарства всегда в окне приёма (+/-1.5 часа),
        # чтобы можно было сразу протестировать выбор таблетки.
        today = date.today().isoformat()
        now = datetime.now()

        def _slot(minutes: int) -> str:
            """Время сегодня: не выходим за границу суток."""
            t = now + timedelta(minutes=minutes)
            if t.date() != now.date():
                t = now
            return t.strftime("%H:%M")

        def _med(**kw) -> Medication:
            base = dict(
                patient_id=user.id,
                mode="times",
                times=["08:00"],
                weekdays=[],
                interval_hours=None,
                anchor_time="08:00",
                specific=[],
                start_date=today,
                duration_days=14,
                note="",
                active=1,
            )
            base.update(kw)
            return Medication(**base)

        # 1-2: обычный режим «каждый день»
        db.add(_med(name="Витамин D", dosage="1000 МЕ", times=["10:00"],
                    note="после еды"))
        db.add(_med(name="Ибупрофен", dosage="200 мг", times=["20:00"],
                    note="после еды, не на голодный желудок"))
        # 3-4: в окне +/-1.5 часа от «сейчас» — готовы к выбору
        db.add(_med(name="Эналаприл", dosage="5 мг", times=[_slot(-30)]))
        db.add(_med(name="Аспирин Кардио", dosage="100 мг", times=[_slot(25)],
                    note="после еды, запивать водой"))
        # 5: режим «каждые N часов»
        db.add(_med(name="Магний B6", dosage="200 мг", mode="interval",
                    interval_hours=8, anchor_time=_slot(-30)))
        # 6: только в выбранные дни недели (пн, ср, пт, вс)
        db.add(_med(name="Кальций D3", dosage="600 мг", times=["19:00"],
                    weekdays=[0, 2, 4, 6], note="после еды"))
        db.commit()
    return user


@app.post("/api/v1/auth/demo", response_model=TokenOut)
def demo_login(
    body: DemoLoginIn,
    response: Response,
    request: Request,
    db: Session = Depends(get_db),
):
    """MVP без авторизации: вход одной кнопкой — опекун или пенсионер."""
    LIMITER.check(f"demo:{_client_key(request)}", limit=30, window_sec=300)

    guardian = _demo_guardian(db)
    if body.role == "patient":
        user = _demo_patient(db, guardian)
    else:
        user = guardian
        # если демо-пациента удалили (например, при сбросе БД),
        # пересоздаём — иначе дашборд опекуна останется пустым
        if not load_actor(db, user.id, user.username).patients:
            _demo_patient(db, guardian)

    actor = load_actor(db, user.id, user.username)
    access, refresh = issue_token_pair(db, user.id)
    set_auth_cookies(response, access, refresh)
    return TokenOut(
        token=access,
        user_id=user.id,
        username=user.username,
        role=actor.role,
        org_id=actor.org_id,
        email=user.email,
        email_verified=bool(user.email_verified),
        display_name=user.display_name,
        patients=list(actor.patients),
    )


@app.get("/api/v1/auth/me", response_model=TokenOut)
def me(actor: Actor = Depends(get_actor), db: Session = Depends(get_db)):
    user = db.get(User, actor.user_id)
    return TokenOut(
        token="-",
        user_id=actor.user_id,
        username=actor.username,
        role=actor.role,
        org_id=actor.org_id,
        email=user.email if user else None,
        email_verified=bool(user.email_verified) if user else False,
        display_name=user.display_name if user else "",
        patients=list(actor.patients),
    )


@app.get("/api/v1/account", response_model=AccountOut)
def get_account(actor: Actor = Depends(get_actor), db: Session = Depends(get_db)):
    user = db.get(User, actor.user_id)
    ensure(user is not None, "Аккаунт не найден", 404)
    return _account_out(user, actor)


def _account_out(user: User, actor: Actor) -> AccountOut:
    return AccountOut(
        id=user.id,
        username=user.username,
        email=user.email,
        role=actor.role,
        org_id=actor.org_id,
        first_name=user.first_name or "",
        last_name=user.last_name or "",
        display_name=user.display_name or "",
        birth_date=user.birth_date or "",
        email_verified=bool(user.email_verified),
        is_active=bool(user.is_active),
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


def _apply_account_fields(db: Session, user: User, body: AccountUpdate) -> None:
    """Переименование, email и дата рождения — общий код для себя и для пациента.

    None — не трогать, "" — очистить.
    """
    if body.username is not None:
        username = _validate_username(body.username)
        taken = (
            db.query(User)
            .filter(User.username == username, User.id != user.id)
            .first()
        )
        if taken:
            raise HTTPException(409, "Имя пользователя занято")
        user.username = username

    for field in ("first_name", "last_name", "display_name"):
        value = getattr(body, field)
        if value is not None:
            setattr(user, field, value)

    if body.email is not None:
        if body.email.strip() == "":
            # очистка: сбрасываем email и подтверждение
            user.email = None
            user.email_verified = 0
        else:
            email = _validate_email(body.email)
            taken = (
                db.query(User).filter(User.email == email, User.id != user.id).first()
            )
            if taken:
                raise HTTPException(409, "Этот email уже занят")
            if email != user.email:
                user.email = email
                user.email_verified = 0  # подтверждать заново

    if body.birth_date is not None:
        user.birth_date = _validate_birth_date(body.birth_date)


@app.patch("/api/v1/account", response_model=AccountOut)
def update_account(
    body: AccountUpdate,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    user = db.get(User, actor.user_id)
    ensure(user is not None, "Аккаунт не найден", 404)
    _apply_account_fields(db, user, body)
    db.commit()
    _audit(db, actor.user_id, "account.update", actor.user_id)
    db.commit()
    return _account_out(user, actor)


@app.delete("/api/v1/account")
def delete_own_account(
    response: Response,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    """Полное удаление своего аккаунта вместе со всеми данными."""
    user = db.get(User, actor.user_id)
    ensure(user is not None, "Аккаунт не найден", 404)
    _delete_user_completely(db, user, actor.user_id)
    db.commit()
    clear_auth_cookies(response)
    return {"status": "deleted"}


# ---------- организации ----------

@app.post("/api/v1/organizations", response_model=OrgOut, status_code=201)
def create_org(
    body: OrgCreate,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    org = Organization(id=str(uuid.uuid4()), name=body.name)
    db.add(org)
    db.add(Membership(user_id=actor.user_id, org_id=org.id, role=Role.ORG_ADMIN.value))
    _audit(db, actor.user_id, "org.create", org.id)
    db.commit()
    refresh_actor(db, actor.user_id)
    return OrgOut(id=org.id, name=org.name)


@app.post(
    "/api/v1/organizations/{org_id}/members",
    response_model=OrgMemberOut,
    status_code=201,
)
def add_member(
    org_id: str,
    body: OrgMemberAdd,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    ensure(db.get(Organization, org_id) is not None, "Организация не найдена", 404)
    ensure(can_manage_org(actor, org_id), "Нужна роль администратора организации")
    user = db.query(User).filter(
        or_(User.username == body.username, User.email == body.username)
    ).first()
    ensure(user is not None, "Пользователь не найден", 404)
    exists = (
        db.query(Membership)
        .filter(Membership.user_id == user.id, Membership.org_id == org_id)
        .first()
    )
    ensure(exists is None, "Уже является членом организации", 409)

    membership = Membership(user_id=user.id, org_id=org_id, role=body.role.value)
    db.add(membership)
    _audit(db, actor.user_id, "org.member.add", f"{user.id}:{body.role.value}")
    db.commit()
    refresh_actor(db, user.id)
    return OrgMemberOut(
        user_id=user.id, username=user.username, role=body.role, org_id=org_id
    )


@app.get("/api/v1/organizations/{org_id}/patients", response_model=list[OrgMemberOut])
def org_patients(
    org_id: str,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    ensure(db.get(Organization, org_id) is not None, "Организация не найдена", 404)
    ensure(can_view_org(db, actor, org_id), "Нет доступа к этой организации")
    rows = (
        db.query(Membership.user_id, Membership.role)
        .filter(Membership.org_id == org_id, Membership.role == Role.PATIENT.value)
        .all()
    )
    names = usernames_for(db, {r.user_id for r in rows})
    return [
        OrgMemberOut(
            user_id=r.user_id,
            username=names.get(r.user_id, ""),
            role=Role.PATIENT,
            org_id=org_id,
        )
        for r in rows
    ]


# ---------- одиночный режим: связь опекун ↔ пациент ----------

@app.post("/api/v1/links", status_code=201)
def create_link(
    body: LinkCreate,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    ensure(
        actor.role is Role.GUARDIAN and not actor.in_org,
        "Только опекун в одиночном режиме может создавать связь",
    )
    patient = db.query(User).filter(
        or_(User.username == body.patient_username, User.email == body.patient_username)
    ).first()
    ensure(patient is not None, "Пациент не найден", 404)
    exists = (
        db.query(GuardianPatient)
        .filter(
            GuardianPatient.guardian_id == actor.user_id,
            GuardianPatient.patient_id == patient.id,
        )
        .first()
    )
    ensure(exists is None, "Связь уже существует", 409)

    db.add(
        GuardianPatient(
            guardian_id=actor.user_id, patient_id=patient.id, org_id=None
        )
    )
    _audit(db, actor.user_id, "link.create", patient.id)
    db.commit()
    refresh_actor(db, actor.user_id)
    return {"guardian_id": actor.user_id, "patient_id": patient.id}


# ---------- устройства ----------

@app.post("/api/v1/devices", response_model=DeviceOut, status_code=201)
def bind_device(
    body: DeviceCreate,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    ensure(can_view_patient(db, actor, body.patient_id), "Нет доступа к этому пациенту")
    existing = db.query(Device).filter(Device.device_id == body.device_id).first()
    if existing:
        ensure(existing.patient_id == body.patient_id, "Устройство уже привязано", 409)
        return existing
    device = Device(
        id=str(uuid.uuid4()), device_id=body.device_id, patient_id=body.patient_id
    )
    db.add(device)
    _audit(db, actor.user_id, "device.bind", body.device_id)
    db.commit()
    return device


@app.get("/api/v1/devices", response_model=list[DeviceOut])
def list_devices(
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    visible = visible_patients(db, actor)
    if not visible:
        return []
    return db.query(Device).filter(Device.patient_id.in_(visible)).all()


# ---------- пациенты, доступные актёру ----------

@app.get("/api/v1/patients", response_model=list[OrgMemberOut])
def list_visible_patients(
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    visible = visible_patients(db, actor)
    names = usernames_for(db, visible)
    return [
        OrgMemberOut(
            user_id=uid,
            username=names.get(uid, ""),
            role=Role.PATIENT,
            org_id=actor.org_id or "",
        )
        for uid in sorted(visible)
    ]


@app.post("/api/v1/patients/invite", response_model=PatientInviteOut, status_code=201)
def invite_patient(
    body: PatientInviteIn,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    """Опекун создаёт аккаунт пациента и получает ссылку для входа."""
    ensure(actor.role is not Role.PATIENT, "Пациент не может создавать пациентов")
    email = (body.email or "").strip().lower() or None
    if email:
        email = _validate_email(email)
        if db.query(User).filter(User.email == email).first():
            raise HTTPException(409, "Этот email уже зарегистрирован")

    display = f"{body.first_name} {body.last_name}".strip()
    base = (email.split("@")[0] if email else display or "patient")
    username = base.replace(".", "_").replace(" ", "_")[:40] or "patient"
    suffix = 1
    original = username
    while db.query(User).filter(User.username == username).first():
        suffix += 1
        username = f"{original}_{suffix}"

    org_id = actor.org_id
    user = User(
        id=str(uuid.uuid4()),
        username=username,
        password_hash=hash_password(uuid.uuid4().hex),
        email=email,
        first_name=body.first_name,
        last_name=body.last_name,
        display_name=display or username,
        email_verified=0,
        is_active=1,
    )
    db.add(user)
    db.commit()  # сначала пользователь: без этого FK на users падает
    db.add(Membership(user_id=user.id, org_id=org_id, role=Role.PATIENT.value))
    db.add(
        GuardianPatient(
            guardian_id=actor.user_id, patient_id=user.id, org_id=org_id
        )
    )

    token_url, expires = _create_invite(db, user.id, actor.user_id)
    _audit(db, actor.user_id, "patient.invite", user.id)
    db.commit()
    return PatientInviteOut(
        patient_id=user.id,
        username=username,
        invite_url=token_url,
        expires_at=expires,
    )


@app.get("/api/v1/invite/{token}")
def accept_patient_invite(token: str, db: Session = Depends(get_db)):
    """Пациент переходит по ссылке от опекуна — получает сессию."""
    row = (
        db.query(InviteLink)
        .filter(InviteLink.token_hash == _invite_hash(token), InviteLink.used == 0)
        .order_by(InviteLink.id.desc())
        .first()
    )
    if row is None or row.expires_at < _utcnow():
        raise HTTPException(400, "Ссылка недействительна или истекла")
    user = db.get(User, row.patient_id)
    if user is None:
        raise HTTPException(400, "Пациент не найден")
    row.used = 1
    user.email_verified = 1
    db.commit()

    access, refresh = issue_token_pair(db, user.id)
    _audit(db, user.id, "invite.accepted", user.id)
    db.commit()
    response = RedirectResponse(settings.frontend_base_url + "/")
    set_auth_cookies(response, access, refresh)
    return response


# ---------- профиль пациента (для опекуна) ----------

@app.get("/api/v1/patients/{patient_id}", response_model=PatientProfileOut)
def patient_profile(
    patient_id: str,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    ensure(can_view_patient(db, actor, patient_id), "Нет доступа к пациенту")
    user = db.get(User, patient_id)
    ensure(user is not None, "Пациент не найден", 404)
    return PatientProfileOut(
        user_id=user.id,
        username=user.username,
        email=user.email,
        display_name=user.display_name or user.username,
        first_name=user.first_name or "",
        last_name=user.last_name or "",
        birth_date=user.birth_date or "",
        created_at=user.created_at,
        last_login_at=user.last_login_at,
        email_verified=bool(user.email_verified),
        is_active=bool(user.is_active),
    )


@app.patch("/api/v1/patients/{patient_id}", response_model=PatientProfileOut)
def update_patient(
    patient_id: str,
    body: AccountUpdate,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    """Опекун переименовывает пациента, ставит/снимает email и дату рождения."""
    ensure(can_manage_patient(db, actor, patient_id), "Нет доступа к пациенту")
    user = db.get(User, patient_id)
    ensure(user is not None, "Пациент не найден", 404)
    ensure(user.id != actor.user_id, "Используйте «Мой аккаунт» для себя", 400)
    _apply_account_fields(db, user, body)
    db.commit()
    _audit(db, actor.user_id, "patient.update", patient_id)
    db.commit()
    return patient_profile(patient_id, actor, db)


@app.delete("/api/v1/patients/{patient_id}")
def delete_patient(
    patient_id: str,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    """Полное удаление аккаунта пациента вместе со всеми его данными."""
    ensure(can_manage_patient(db, actor, patient_id), "Нет доступа к пациенту")
    user = db.get(User, patient_id)
    ensure(user is not None, "Пациент не найден", 404)
    ensure(user.id != actor.user_id, "Себя удалить можно из «Мой аккаунт»", 400)
    _delete_user_completely(db, user, actor.user_id)
    db.commit()
    return {"status": "deleted"}


def _delete_user_completely(db: Session, user: User, actor_id: str) -> None:
    """Каскад: данные пользователя → ссылки → сам аккаунт.

    Таблицы без FK-каскада чистим вручную, в порядке от детей к родителям.
    """
    uid = user.id

    # дозы → их сессии → события сессий
    dose_ids = [r.id for r in db.query(Dose.id).filter(Dose.patient_id == uid).all()]
    if dose_ids:
        session_ids = [
            r.id
            for r in db.query(VerificationSession.id)
            .filter(VerificationSession.dose_id.in_(dose_ids))
            .all()
        ]
        if session_ids:
            db.query(SessionEvent).filter(
                SessionEvent.session_id.in_(session_ids)
            ).delete(synchronize_session=False)
        db.query(VerificationSession).filter(
            VerificationSession.id.in_(session_ids)
        ).delete(synchronize_session=False)
        db.query(Dose).filter(Dose.id.in_(dose_ids)).delete(synchronize_session=False)

    db.query(Medication).filter(Medication.patient_id == uid).delete(
        synchronize_session=False
    )
    db.query(Device).filter(Device.patient_id == uid).delete(synchronize_session=False)
    db.query(InviteLink).filter(
        or_(InviteLink.patient_id == uid, InviteLink.guardian_id == uid)
    ).delete(synchronize_session=False)
    db.query(GuardianPatient).filter(
        or_(GuardianPatient.patient_id == uid, GuardianPatient.guardian_id == uid)
    ).delete(synchronize_session=False)
    db.query(Membership).filter(Membership.user_id == uid).delete(
        synchronize_session=False
    )
    db.query(RefreshToken).filter(RefreshToken.user_id == uid).delete(
        synchronize_session=False
    )
    db.query(PushSubscription).filter(PushSubscription.user_id == uid).delete(
        synchronize_session=False
    )
    if user.email:
        db.query(MagicLink).filter(MagicLink.email == user.email).delete(
            synchronize_session=False
        )
    _audit(db, actor_id, "account.delete", uid)
    db.delete(user)


@app.post("/api/v1/patients/{patient_id}/invite", response_model=PatientInviteOut, status_code=201)
def reissue_patient_invite(
    patient_id: str,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    """Новая ссылка для входа (старые сгорают)."""
    ensure(can_view_patient(db, actor, patient_id), "Нет доступа к пациенту")
    user = db.get(User, patient_id)
    ensure(user is not None, "Пациент не найден", 404)
    token_url, expires = _create_invite(db, user.id, actor.user_id)
    _audit(db, actor.user_id, "patient.reinvite", user.id)
    db.commit()
    return PatientInviteOut(
        patient_id=user.id,
        username=user.username,
        invite_url=token_url,
        expires_at=expires,
    )


@app.get("/api/v1/patients/{patient_id}/doses", response_model=list[DoseOut])
def patient_doses(
    patient_id: str,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    ensure(can_view_patient(db, actor, patient_id), "Нет доступа к пациенту")
    return (
        db.query(Dose)
        .filter(Dose.patient_id == patient_id)
        .order_by(Dose.created_at.desc())
        .limit(50)
        .all()
    )


# ---------- приёмные лекарства ----------

@app.get("/api/v1/patients/{patient_id}/medications", response_model=list[MedicationOut])
def list_medications(
    patient_id: str,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    ensure(can_view_patient(db, actor, patient_id), "Нет доступа к пациенту")
    return (
        db.query(Medication)
        .filter(Medication.patient_id == patient_id, Medication.active == 1)
        .order_by(Medication.id)
        .all()
    )


@app.post(
    "/api/v1/patients/{patient_id}/medications",
    response_model=MedicationOut,
    status_code=201,
)
def add_medication(
    patient_id: str,
    body: MedicationIn,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    ensure(can_view_patient(db, actor, patient_id), "Нет доступа к пациенту")
    _validate_schedule(body)
    med = Medication(
        patient_id=patient_id,
        name=body.name,
        dosage=body.dosage,
        mode=body.mode,
        times=body.times if body.mode == "times" else [],
        weekdays=body.weekdays,
        interval_hours=body.interval_hours if body.mode == "interval" else None,
        anchor_time=body.anchor_time,
        specific=body.specific if body.mode == "specific" else [],
        start_date=body.start_date,
        duration_days=body.duration_days,
        note=body.note,
        active=1,
    )
    db.add(med)
    _audit(db, actor.user_id, "medication.add", f"{patient_id}:{body.name}")
    db.commit()
    return med


@app.patch(
    "/api/v1/patients/{patient_id}/medications/{med_id}",
    response_model=MedicationOut,
)
def update_medication(
    patient_id: str,
    med_id: int,
    body: MedicationIn,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    ensure(can_view_patient(db, actor, patient_id), "Нет доступа к пациенту")
    med = db.get(Medication, med_id)
    ensure(med is not None and med.patient_id == patient_id, "Препарат не найден", 404)
    _validate_schedule(body)
    med.name = body.name
    med.dosage = body.dosage
    med.mode = body.mode
    med.times = body.times if body.mode == "times" else []
    med.weekdays = body.weekdays
    med.interval_hours = body.interval_hours if body.mode == "interval" else None
    med.anchor_time = body.anchor_time
    med.specific = body.specific if body.mode == "specific" else []
    med.start_date = body.start_date
    med.duration_days = body.duration_days
    med.note = body.note
    _audit(db, actor.user_id, "medication.update", f"{patient_id}:{med_id}")
    db.commit()
    return med


@app.delete("/api/v1/patients/{patient_id}/medications/{med_id}")
def delete_medication(
    patient_id: str,
    med_id: int,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    ensure(can_view_patient(db, actor, patient_id), "Нет доступа к пациенту")
    med = db.get(Medication, med_id)
    ensure(med is not None and med.patient_id == patient_id, "Препарат не найден", 404)
    med.active = 0
    _audit(db, actor.user_id, "medication.delete", f"{patient_id}:{med_id}")
    db.commit()
    return {"status": "deleted"}


# ---------- расписание приёма ----------

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
# Локальный сдвиг сервера: расписание задаётся в локальном времени пользователя,
# а в БД дозы хранятся наивным UTC — приводим оба к локальным для сравнения.
_LOCAL_OFFSET = datetime.now().astimezone().utcoffset() or timedelta(0)
# Сколько времени считаем приём «в окне»: за 15 мин до и 2 ч после.
_OCC_EARLY = timedelta(minutes=15)
_OCC_LATE = timedelta(hours=2)
# Просрочка без дозы — приём считается пропущенным.
_OCC_GRACE = timedelta(minutes=60)
# Окно блокировки входа после серии неудачных паролей.
_LOCKOUT = timedelta(minutes=15)


def _to_local(dt: datetime | None) -> datetime | None:
    """Наивное UTC-время из БД → наивное локальное время."""
    return None if dt is None else dt + _LOCAL_OFFSET


def _validate_schedule(body: MedicationIn) -> None:
    if body.mode == "times":
        if not body.times:
            raise HTTPException(422, "Укажите хотя бы одно время приёма")
        for value in body.times:
            if not _TIME_RE.match(str(value)):
                raise HTTPException(422, f"Неверное время «{value}» — формат ЧЧ:ММ")
    elif body.mode == "interval":
        if not body.interval_hours:
            raise HTTPException(422, "Укажите интервал в часах")
        if not _TIME_RE.match(str(body.anchor_time or "")):
            raise HTTPException(422, "Неверное время первого приёма — формат ЧЧ:ММ")
    else:  # specific
        if not body.specific:
            raise HTTPException(422, "Добавьте хотя бы одну дату и время")
        for value in body.specific:
            try:
                datetime.fromisoformat(str(value))
            except ValueError:
                raise HTTPException(422, f"Неверная дата и время «{value}»") from None
    if body.start_date:
        try:
            date.fromisoformat(body.start_date)
        except ValueError:
            raise HTTPException(422, "Неверная дата начала — формат ГГГГ-ММ-ДД") from None


def _occurrences(sch: Medication, day_from: date, day_to: date) -> list[datetime]:
    """Все моменты приёма лекарства в диапазоне дат (локальное время, naive)."""
    weekdays = list(sch.weekdays or [])
    start = date.fromisoformat(sch.start_date) if sch.start_date else day_from
    end = start + timedelta(days=max(sch.duration_days or 1, 1))  # последний день курса
    out: list[datetime] = []

    def keep(values: list[datetime]) -> list[datetime]:
        """Отбрасываем дни, не отмеченные в чекбоксах дней недели."""
        if not weekdays:
            return values
        return [m for m in values if m.weekday() in weekdays]

    if sch.mode == "specific":
        for value in sch.specific or []:
            try:
                moment = datetime.fromisoformat(str(value))
            except (TypeError, ValueError):
                continue
            if day_from <= moment.date() <= day_to:
                out.append(moment)
        return sorted(keep(out))

    lo = max(start, day_from)
    hi = min(end, day_to + timedelta(days=1))  # [lo, hi)

    if sch.mode == "interval":
        hours = float(sch.interval_hours or 0)
        if hours <= 0:
            return []
        hour, minute = str(sch.anchor_time or "08:00").split(":")
        step = timedelta(hours=hours)
        moment = datetime.combine(start, dtime(int(hour), int(minute)))
        course_end = moment + timedelta(days=max(sch.duration_days or 1, 1))
        window_lo = datetime.combine(lo, dtime(0, 0))
        window_hi = datetime.combine(hi, dtime(0, 0))
        if moment < window_lo:
            moment += step * int((window_lo - moment) / step)
        while moment < course_end and moment < window_hi:
            if moment >= window_lo:
                out.append(moment)
                if len(out) >= 1000:
                    break
            moment += step
        return keep(out)

    # mode == "times"
    day = lo
    while day < hi:
        # день недели проверяем заранее — не тратим лимит на отброшенные дни
        if not weekdays or day.weekday() in weekdays:
            for value in sch.times or []:
                if not _TIME_RE.match(str(value)):
                    continue
                hour, minute = str(value).split(":")
                out.append(datetime.combine(day, dtime(int(hour), int(minute))))
                if len(out) >= 500:
                    return sorted(out)
        day += timedelta(days=1)
    return sorted(out)


def _occurrence_status(
    at: datetime,
    dose_times: list[datetime],
    doses: list[Dose],
) -> tuple[str, str | None]:
    """Статус одной точки расписания: привязываем дозу в окне.

    Дозы отсортированы по времени, поэтому окно ищется бинарным поиском —
    иначе на каждой точке пришлось бы сканировать все дозы (O(N×M)).
    """
    i = bisect.bisect_left(dose_times, at - _OCC_EARLY)
    if i < len(dose_times) and dose_times[i] <= at + _OCC_LATE:
        dose = doses[i]
        if dose.status in ("taken", "missed", "suspicious"):
            return dose.status, dose.id
        return "due", dose.id  # pending/dispensed — приём в процессе

    now = datetime.now()
    if now < at:
        return "upcoming", None
    if now <= at + _OCC_GRACE:
        return "due", None
    return "missed", None


# Демо-пациент: две таблетки, которые всегда готовы к приёму — «до еды»
# и «после еды». Сдвигаем время к текущему, пока по лекарству нет дозы.
_DEMO_WINDOW_MEDS = {
    "Эналаприл": -20,      # до еды — подходит, когда ещё не ели
    "Аспирин Кардио": 20,  # после еды — подходит, когда уже поели
}


def _slide_demo_schedule(db: Session, patient_id: str) -> None:
    """Демо: держим по одной таблетке в окне +/-1.5 часа от «сейчас».

    Иначе при первом входе через час-два окно пустеет и скриншот
    «По времени сейчас ничего не нужно принимать» повторяется.
    Сдвигаем только пока по лекарству нет дозы за сегодня — начатый
    приём не «уезжает».
    """
    patient = db.get(User, patient_id)
    if patient is None or patient.username != "demo-patient":
        return

    now = datetime.now().replace(second=0, microsecond=0)
    today = now.date()

    meds = (
        db.query(Medication)
        .filter(
            Medication.patient_id == patient_id,
            Medication.active == 1,
            Medication.name.in_(list(_DEMO_WINDOW_MEDS)),
        )
        .all()
    )
    if not meds:
        return

    # дозы за сегодня по этим лекарствам — если есть, окно заморожено
    busy_ids = {str(m.id) for m in meds}
    taken = {
        d.schedule_id
        for d in db.query(Dose)
        .filter(
            Dose.patient_id == patient_id,
            Dose.schedule_id.in_(busy_ids),
            Dose.created_at >= datetime.combine(today, dtime(0, 0)) - _LOCAL_OFFSET,
        )
        .all()
    }

    changed = False
    for med in meds:
        if str(med.id) in taken:
            continue
        offset = _DEMO_WINDOW_MEDS.get(med.name, 0)
        target = now + timedelta(minutes=offset)
        # не выходим за границу суток (иначе точка «вчера» не попадёт в день)
        if target.date() != today:
            target = now
        new_time = target.strftime("%H:%M")

        current = (med.times or [""])[0]
        # оставляем в покое, только если время стоит «правильно»:
        # «после еды» — впереди (0..80 мин), «до еды» — недавно прошло (0..80 мин)
        try:
            h, m = current.split(":")
            cur_dt = now.replace(hour=int(h), minute=int(m))
            diff_min = (cur_dt - now).total_seconds() / 60
            if offset >= 0:
                keep = 0 <= diff_min <= 80
            else:
                keep = -80 <= diff_min <= 0
            if keep:
                continue
        except (ValueError, AttributeError):
            pass
        if current == new_time:
            continue
        med.times = [new_time]
        changed = True

    if changed:
        db.commit()


def _schedule_occurrences(
    db: Session, patient_id: str, day_from: date, day_to: date
) -> list[OccurrenceOut]:
    _slide_demo_schedule(db, patient_id)
    meds = (
        db.query(Medication)
        .filter(Medication.patient_id == patient_id, Medication.active == 1)
        .order_by(Medication.id)
        .all()
    )
    if not meds:
        return []

    # Тянем только дозы окна (индекс patient_id+created_at), а не «последние 500»:
    # иначе старые дозы молча выпадали и статусы считались неверно.
    window_start = datetime.combine(day_from - timedelta(days=1), dtime(0, 0))
    window_end = datetime.combine(day_to + timedelta(days=2), dtime(0, 0))
    doses = (
        db.query(Dose)
        .filter(
            Dose.patient_id == patient_id,
            Dose.created_at >= window_start - _LOCAL_OFFSET,
            Dose.created_at <= window_end - _LOCAL_OFFSET,
        )
        .all()
    )
    # Сортируем один раз: дальше статус ищется бинарным поиском.
    # Доза, привязанная к приёму (scheduled_at), хранит локальное время приёма —
    # сравниваем его как есть; свободная доза привязывается по created_at (UTC).
    # Несколько проверок на один приём → оставляем самую «решённую» дозу,
    # иначе старая pending-доза перекрывает финальный taken.
    def _dose_key(d: Dose) -> datetime:
        return d.scheduled_at if d.scheduled_at else _to_local(d.created_at)

    _STATUS_RANK = {"taken": 3, "suspicious": 2, "missed": 2, "dispensed": 1, "pending": 0}

    def _keep(store: dict, key, d: Dose) -> None:
        prev = store.get(key)
        if prev is None or _STATUS_RANK.get(d.status, 0) > _STATUS_RANK.get(prev.status, 0):
            store[key] = d

    # Дозы, привязанные к конкретной точке расписания, — точно знаем, какому
    # лекарству принадлежат: две таблетки на одно время не «подтверждаются»
    # вместе. Дозы без привязки (старые, API) ищем по времени, как раньше.
    by_time: dict[datetime, Dose] = {}
    by_sched: dict[tuple[str, datetime], Dose] = {}
    for d in doses:
        if not d.created_at:
            continue
        t = _dose_key(d)
        if d.schedule_id:
            # medication.id — int, колонка — строка: нормализуем ключ
            _keep(by_sched, (str(d.schedule_id), t), d)
        else:
            _keep(by_time, t, d)

    pairs = sorted(by_time.items(), key=lambda p: p[0])
    dose_times = [t for t, _ in pairs]
    doses_sorted = [d for _, d in pairs]

    # отсортированные списки доз на каждую точку расписания
    sched_lists: dict[str, list[tuple[datetime, Dose]]] = {}
    for (sid, t), d in by_sched.items():
        sched_lists.setdefault(sid, []).append((t, d))
    for rows in sched_lists.values():
        rows.sort(key=lambda p: p[0])
    sched_times: dict[str, list[datetime]] = {}
    sched_doses: dict[str, list[Dose]] = {}
    for sid, rows in sched_lists.items():
        sched_times[sid] = [t for t, _ in rows]
        sched_doses[sid] = [d for _, d in rows]

    items: list[OccurrenceOut] = []
    for sch in meds:
        # дозы именно этого лекарства; если ни одна не попала в окно точки —
        # откатываемся к старым дозам без привязки (фоллбэк по времени)
        s_times = sched_times.get(str(sch.id), [])
        s_doses = sched_doses.get(str(sch.id), [])
        for at in _occurrences(sch, day_from, day_to):
            status, dose_id = _occurrence_status(at, s_times, s_doses)
            if dose_id is None:
                # дозы без привязки к точке (старые/через API) — по времени
                status, dose_id = _occurrence_status(at, dose_times, doses_sorted)
            items.append(
                OccurrenceOut(
                    schedule_id=sch.id,
                    name=sch.name,
                    dosage=sch.dosage or "",
                    note=sch.note or "",
                    at=at,
                    status=status,
                    dose_id=dose_id,
                )
            )
    items.sort(key=lambda o: o.at)
    return items


@app.get("/api/v1/patients/{patient_id}/schedule", response_model=list[OccurrenceOut])
def patient_schedule(
    patient_id: str,
    days: int = 7,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    """Точки расписания с точным временем и статусом — для меню и уведомлений."""
    ensure(can_view_patient(db, actor, patient_id), "Нет доступа к пациенту")
    days = max(1, min(days, 62))
    day_from = datetime.now().date()
    day_to = day_from + timedelta(days=days - 1)
    return _schedule_occurrences(db, patient_id, day_from, day_to)


@app.get("/api/v1/schedule", response_model=list[OccurrenceOut])
def own_schedule(
    days: int = 7,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    """Расписание самого пациента — короткий путь для его приложения."""
    days = max(1, min(days, 62))
    day_from = datetime.now().date()
    day_to = day_from + timedelta(days=days - 1)
    return _schedule_occurrences(db, actor.user_id, day_from, day_to)


# ---------- Web Push ----------

# Уже отправленные напоминания: ключ = user + момент приёма.
# Иначе каждый тик планировщика слал бы одно и то же уведомление.
_PUSH_SENT: dict[str, float] = {}
_PUSH_SENT_LIMIT = 2000


def _push_ready() -> bool:
    return bool(settings.vapid_private_key and settings.push_lead_minutes > 0)


def _forget_stale_subscriptions(db: Session, endpoint: str) -> None:
    """Подписка умерла (404/410) — убираем, иначе шлём в пустоту вечно."""
    db.query(PushSubscription).filter(PushSubscription.endpoint == endpoint).delete(
        synchronize_session=False
    )
    db.commit()


def _send_push(db: Session, sub: PushSubscription, payload: dict) -> None:
    from pywebpush import WebPushException, webpush

    try:
        webpush(
            subscription_info={
                "endpoint": sub.endpoint,
                "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
            },
            data=json.dumps(payload, ensure_ascii=False),
            vapid_private_key=settings.vapid_private_key,
            vapid_claims={"sub": "mailto:noreply@tablets.local"},
            ttl=300,
        )
    except WebPushException as exc:
        status = exc.response.status_code if exc.response is not None else None
        if status in (404, 410):
            _forget_stale_subscriptions(db, sub.endpoint)
        else:
            log.warning("Web Push не ушёл (%s): %s", status, exc)
    except Exception:  # noqa: BLE001 — пуш не должен ронять планировщик
        log.exception("Web Push: непредвиденная ошибка")


@app.get("/api/v1/push/vapid-public-key")
def vapid_public_key():
    return {"key": settings.vapid_public_key, "enabled": _push_ready()}


@app.post("/api/v1/push/subscribe", response_model=PushStatusOut)
def push_subscribe(
    body: PushSubscribeIn,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    ensure(_push_ready(), "Уведомления не настроены на сервере", 503)
    existing = (
        db.query(PushSubscription)
        .filter(PushSubscription.endpoint == body.endpoint)
        .first()
    )
    if existing is None:
        db.add(
            PushSubscription(
                user_id=actor.user_id,
                endpoint=body.endpoint,
                p256dh=body.keys.p256dh,
                auth=body.keys.auth,
            )
        )
    elif existing.user_id != actor.user_id:
        # Тот же endpoint у другого пользователя — перепривязываем.
        existing.user_id = actor.user_id
        existing.p256dh = body.keys.p256dh
        existing.auth = body.keys.auth
    _audit(db, actor.user_id, "push.subscribe", actor.user_id)
    db.commit()
    return _push_status(db, actor)


@app.post("/api/v1/push/unsubscribe", response_model=PushStatusOut)
def push_unsubscribe(
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    db.query(PushSubscription).filter(
        PushSubscription.user_id == actor.user_id
    ).delete(synchronize_session=False)
    _audit(db, actor.user_id, "push.unsubscribe", actor.user_id)
    db.commit()
    return _push_status(db, actor)


def _push_status(db: Session, actor: Actor) -> PushStatusOut:
    count = (
        db.query(PushSubscription)
        .filter(PushSubscription.user_id == actor.user_id)
        .count()
    )
    return PushStatusOut(
        enabled=_push_ready(),
        vapid_public_key=settings.vapid_public_key,
        lead_minutes=settings.push_lead_minutes,
        subscriptions=count,
    )


@app.get("/api/v1/push/status", response_model=PushStatusOut)
def push_status(actor: Actor = Depends(get_actor), db: Session = Depends(get_db)):
    return _push_status(db, actor)


async def _push_scheduler() -> None:
    """Раз в 30 с ищет приёмы, до которых осталось push_lead_minutes."""
    while True:
        await asyncio.sleep(30)
        if not _push_ready():
            continue
        try:
            await asyncio.to_thread(_run_push_cycle)
        except Exception:  # noqa: BLE001 — цикл не должен умирать
            log.exception("Планировщик push упал, повторю через 30 с")


def _run_push_cycle() -> None:
    db = SessionLocal()
    try:
        subs = db.query(PushSubscription).all()
        if not subs:
            return

        now = datetime.now()
        lead = timedelta(minutes=settings.push_lead_minutes)
        window_lo = now + lead - timedelta(seconds=25)
        window_hi = now + lead + timedelta(seconds=25)
        today = now.date()

        by_user: dict[str, list[PushSubscription]] = {}
        for sub in subs:
            by_user.setdefault(sub.user_id, []).append(sub)

        for user_id, user_subs in by_user.items():
            try:
                occurrences = _schedule_occurrences(db, user_id, today, today)
            except Exception:  # noqa: BLE001
                log.exception("Не посчитал расписание для %s", user_id)
                continue
            for occ in occurrences:
                if occ.status not in ("upcoming", "due"):
                    continue
                if not (window_lo <= occ.at <= window_hi):
                    continue
                key = f"{user_id}:{occ.schedule_id}:{occ.at.isoformat()}"
                if key in _PUSH_SENT:
                    continue
                if len(_PUSH_SENT) > _PUSH_SENT_LIMIT:
                    _PUSH_SENT.clear()
                _PUSH_SENT[key] = time.time()

                payload = {
                    "title": "💊 Время приёма",
                    "body": (
                        f"{occ.name}{', ' + occ.dosage if occ.dosage else ''} — "
                        f"сегодня в {occ.at.strftime('%H:%M')}"
                    ),
                    "tag": f"dose-{occ.schedule_id}-{occ.at.isoformat()}",
                    "url": "/",
                }
                for sub in user_subs:
                    _send_push(db, sub, payload)
    finally:
        db.close()


# ---------- дозы ----------

@app.post("/api/v1/doses", response_model=DoseOut, status_code=201)
def create_dose(
    body: DoseCreate,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    patient_id = body.patient_id or (actor.user_id if actor.role is Role.PATIENT else None)
    ensure(patient_id is not None, "Укажи patient_id", 422)
    ensure(can_view_patient(db, actor, patient_id), "Нет доступа к этому пациенту")

    scheduled_at = body.scheduled_at
    schedule_id = body.schedule_id
    if scheduled_at is None:
        # Приём не указан — привязываем сами: подтверждение должно закрывать
        # сегодняшний «пропущенный», а не висеть в списке навсегда.
        today = datetime.now().date()
        occs = _schedule_occurrences(db, patient_id, today, today + timedelta(days=7))
        near = next((o for o in occs if o.status == "due"), None)
        if near is None:
            near = next(
                (o for o in occs if o.status == "missed" and o.at.date() == today),
                None,
            )
        if near is None:
            near = next((o for o in occs if o.status == "upcoming"), None)
        scheduled_at = near.at if near else None
        if near is not None:
            schedule_id = near.schedule_id

    dose = Dose(
        id=str(uuid.uuid4()),
        device_id=body.device_id or settings.device_id,
        patient_id=patient_id,
        expected_pill_type=body.expected_pill_type,
        compartment=body.compartment,
        scheduled_at=scheduled_at,
        schedule_id=str(schedule_id) if schedule_id is not None else None,
        status="pending",
    )
    db.add(dose)
    _audit(db, actor.user_id, "dose.create", dose.id)
    db.commit()
    return dose


@app.get("/api/v1/doses", response_model=list[DoseOut])
def list_doses(
    limit: int = 50,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    visible = visible_patients(db, actor)
    if not visible:
        return []
    return (
        db.query(Dose)
        .filter(Dose.patient_id.in_(visible))
        .order_by(Dose.created_at.desc())
        .limit(limit)
        .all()
    )


@app.post("/api/v1/doses/{dose_id}/dispense", response_model=SessionOut, status_code=202)
def dispense(
    dose_id: str,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    dose = _dose_or_404(db, dose_id)
    ensure(can_view_patient(db, actor, dose.patient_id), "Нет доступа к этой дозе")

    device_id = dose.device_id or settings.device_id
    payload = {
        "cmd": "dispense",
        "dose_id": dose.id,
        "compartment": dose.compartment,
        "ts": _utcnow().isoformat(),
    }
    # закрываем транзакцию чтения перед публикацией (обработчики пишут в БД)
    db.rollback()
    try:
        BUS.publish(command_topic(device_id), payload)
    except BusUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc

    session = (
        db.query(VerificationSession)
        .filter(VerificationSession.dose_id == dose.id)
        .order_by(VerificationSession.started_at.desc())
        .first()
    )
    if session is None:
        raise HTTPException(503, "Сессия верификации не открылась")

    _audit(db, actor.user_id, "dose.dispense", dose.id)
    db.commit()
    return _session_out(session)


# ---------- сессии верификации ----------

@app.post("/api/v1/sessions", response_model=SessionOut, status_code=201)
def create_session(
    body: SessionCreate,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    dose = _dose_or_404(db, body.dose_id)
    ensure(can_view_patient(db, actor, dose.patient_id), "Нет доступа к этой дозе")
    existing = (
        db.query(VerificationSession)
        .filter(
            VerificationSession.dose_id == dose.id,
            VerificationSession.status == "open",
        )
        .first()
    )
    if existing:
        return _session_out(existing)

    session = VerificationSession(
        id=str(uuid.uuid4()),
        dose_id=dose.id,
        device_id=dose.device_id or "",
        window_sec=body.window_sec,
        status="open",
    )
    db.add(session)
    db.commit()
    ENGINES[session.id] = DecisionEngine(
        DecisionConfig(expected_pill_type=dose.expected_pill_type)
    )
    return _session_out(session)


@app.post("/api/v1/sessions/{session_id}/events", response_model=SessionOut)
def add_event(
    session_id: str,
    body: EventIn,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    row = _session_scope(db, actor, session_id)
    if row.status == "closed":
        raise HTTPException(409, "Сессия уже закрыта")

    dose = db.get(Dose, row.dose_id)
    engine = _get_engine(session_id, db, dose.expected_pill_type if dose else None)
    decision = engine.ingest(body.type, body.ts, **body.payload)

    db.add(
        SessionEvent(
            session_id=session_id,
            type=body.type.value,
            ts=body.ts,
            payload=body.payload,
        )
    )
    row.verdict = decision.verdict.value
    row.confidence = decision.confidence
    row.reasons = decision.reasons
    db.commit()
    return _session_out(row)


def _pipeline_for(session_id: str, row: VerificationSession, db: Session) -> FramePipeline:
    """Кадровый пайплайн, разделяющий движок с ручным путём E1..E5."""

    def _record(event_type, ts, payload):
        db.add(
            SessionEvent(
                session_id=session_id,
                type=event_type.value,
                ts=ts,
                payload=payload,
            )
        )
        db.commit()

    dose = db.get(Dose, row.dose_id)
    pipe = FRAME_PIPELINE.get(session_id)
    if pipe is None:
        pipe = FramePipeline(
            dose_id=row.dose_id,
            engine=_get_engine(session_id, db, dose.expected_pill_type if dose else None),
            on_event=_record,
        )
        FRAME_PIPELINE[session_id] = pipe
    _touch_session(session_id)
    return pipe


@app.post("/api/v1/sessions/{session_id}/frames", response_model=FrameOut)
def push_frame(
    session_id: str,
    body: FrameIn,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    """Кадр из камеры -> детекторы -> события E1..E5.

    Если opencv/mediapipe не установлены, возвращает available=False —
    тогда клиент переходит в ручной режим подачи событий.
    """
    row = _session_scope(db, actor, session_id)
    if row.status == "closed":
        raise HTTPException(409, "Сессия уже закрыта")

    try:
        import base64

        import cv2
        import numpy as np
    except ImportError as exc:
        return FrameOut(available=False, reason=f"Зависимости не установлены: {exc}")

    try:
        raw = base64.b64decode(body.image_b64.split(",")[-1])
        frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise ValueError("Не удалось декодировать кадр")
    except Exception as exc:  # noqa: BLE001 — клиенту нужна понятная причина
        return FrameOut(available=False, reason=str(exc))

    dose = db.get(Dose, row.dose_id)
    engine = _get_engine(session_id, db, dose.expected_pill_type if dose else None)
    try:
        _pipeline_for(session_id, row, db).push_frame(frame, body.ts)
    except (RuntimeError, FileNotFoundError) as exc:
        return FrameOut(available=False, reason=str(exc))

    decision = engine.current()
    row.verdict = decision.verdict.value
    row.confidence = decision.confidence
    row.reasons = decision.reasons
    db.commit()
    return FrameOut(
        available=True,
        events=[event.type.value for event in engine.events],
        verdict=decision.verdict,
        confidence=decision.confidence,
        reasons=decision.reasons,
    )


@app.get("/api/v1/sessions/{session_id}", response_model=SessionOut)
def get_session(
    session_id: str,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    return _session_out(_session_scope(db, actor, session_id))


@app.post("/api/v1/sessions/{session_id}/finalize", response_model=SessionOut)
def finalize_session(
    session_id: str,
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
):
    row = _session_scope(db, actor, session_id)
    if row.status == "closed":
        return _session_out(row)

    dose = db.get(Dose, row.dose_id)
    engine = _get_engine(session_id, db, dose.expected_pill_type if dose else None)
    decision = engine.finalize()

    row.status = "closed"
    row.verdict = decision.verdict.value
    row.confidence = decision.confidence
    row.reasons = decision.reasons
    row.ended_at = _utcnow()

    if dose is not None:
        dose.status = decision.verdict.value
    _audit(db, actor.user_id, "session.finalize", f"{session_id}:{decision.verdict.value}")
    db.commit()
    ENGINES.pop(session_id, None)
    FRAME_PIPELINE.pop(session_id, None)
    return _session_out(row)


# ---------- веб-интерфейс (PWA) ----------
# Монтируется последним: маршруты API выше имеют приоритет.
WEB_DIR = Path(__file__).resolve().parents[2] / "web"
if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
