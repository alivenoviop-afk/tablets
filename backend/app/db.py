from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    create_engine,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Session, relationship, sessionmaker

from .config import get_settings


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


settings = get_settings()
_is_sqlite = settings.database_url.startswith("sqlite")
engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False} if _is_sqlite else {},
    pool_pre_ping=True,
)

if _is_sqlite:
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        # Ссылочная целостность: без этого каскады держатся только на
        # ручной чистке, и осиротевшие строки остаются в БД молча.
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


# ---------- оргструктура ----------

class Organization(Base):
    __tablename__ = "organizations"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    created_at = Column(DateTime, default=_utcnow)

    memberships = relationship("Membership", back_populates="org")


class User(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True)
    username = Column(String, unique=True, index=True, nullable=False)
    password_hash = Column(String, nullable=False)
    email = Column(String, unique=True, index=True, nullable=True)
    phone = Column(String, unique=True, index=True, nullable=True)
    google_sub = Column(String, unique=True, index=True, nullable=True)
    display_name = Column(String, default="")
    first_name = Column(String, default="")
    last_name = Column(String, default="")
    birth_date = Column(String, default="")  # YYYY-MM-DD, пусто = не указано
    email_verified = Column(Integer, default=0)
    is_active = Column(Integer, default=1)
    last_login_at = Column(DateTime, nullable=True)
    failed_logins = Column(Integer, default=0)
    failed_logins_at = Column(DateTime, nullable=True)  # когда началась серия неудач
    created_at = Column(DateTime, default=_utcnow)

    memberships = relationship("Membership", back_populates="user")


class Membership(Base):
    """Роль пользователя в контексте: org_id = NULL → одиночный режим."""

    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("user_id", "org_id", name="uq_user_org"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    org_id = Column(String, ForeignKey("organizations.id"), index=True, nullable=True)
    role = Column(String, nullable=False)  # patient | guardian | staff | org_admin
    created_at = Column(DateTime, default=_utcnow)

    user = relationship("User", back_populates="memberships")
    org = relationship("Organization", back_populates="memberships")


class GuardianPatient(Base):
    """Связь опекун ↔ пациент в одиночном режиме (1:1)."""

    __tablename__ = "guardian_patient"
    __table_args__ = (UniqueConstraint("guardian_id", "patient_id", name="uq_guardian_patient"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    guardian_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    patient_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    org_id = Column(String, ForeignKey("organizations.id"), index=True, nullable=True)
    created_at = Column(DateTime, default=_utcnow)


class Device(Base):
    __tablename__ = "devices"

    id = Column(String, primary_key=True)
    device_id = Column(String, unique=True, index=True, nullable=False)
    patient_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    org_id = Column(String, ForeignKey("organizations.id"), index=True, nullable=True)
    created_at = Column(DateTime, default=_utcnow)


class MagicLink(Base):
    __tablename__ = "magic_links"

    id = Column(Integer, primary_key=True, autoincrement=True)
    email = Column(String, index=True, nullable=False)
    token_hash = Column(String, unique=True, index=True, nullable=False)
    role = Column(String, default="guardian")
    expires_at = Column(DateTime, nullable=False)
    used = Column(Integer, default=0)
    created_at = Column(DateTime, default=_utcnow)


class InviteLink(Base):
    __tablename__ = "invite_links"

    id = Column(Integer, primary_key=True, autoincrement=True)
    patient_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    guardian_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    token_hash = Column(String, unique=True, index=True, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used = Column(Integer, default=0)
    created_at = Column(DateTime, default=_utcnow)


class Medication(Base):
    """Принимаемое лекарство вместе со своим расписанием приёма.

    Расписание — неотъемлемая часть лекарства:
        times    — каждый день в указанные времена;
        interval — каждые interval_hours начиная с anchor_time;
        specific — точный список дат и времени.
    """

    __tablename__ = "medications"

    id = Column(Integer, primary_key=True, autoincrement=True)
    patient_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    name = Column(String, nullable=False)
    dosage = Column(String, default="")
    mode = Column(String, default="times")
    times = Column(JSON, default=list)            # ["08:00", "20:00"]
    # Дни недели курса: [0..6], где 0 — понедельник.
    # Пустой список = принимать в любой день (обратная совместимость).
    weekdays = Column(JSON, default=list)
    interval_hours = Column(Float, nullable=True)  # для mode=interval
    anchor_time = Column(String, default="08:00")  # для mode=interval
    specific = Column(JSON, default=list)          # ["2026-11-28T09:00", ...]
    start_date = Column(String, default="")        # YYYY-MM-DD
    duration_days = Column(Integer, default=7)
    note = Column(String, default="")
    active = Column(Integer, default=1)
    created_at = Column(DateTime, default=_utcnow)


class PushSubscription(Base):
    """Подписка Web Push: браузер отдаёт endpoint и ключи шифрования."""

    __tablename__ = "push_subscriptions"
    __table_args__ = (UniqueConstraint("endpoint", name="uq_push_endpoint"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    endpoint = Column(String, nullable=False)
    p256dh = Column(String, nullable=False)  # ключ шифрования сообщения
    auth = Column(String, nullable=False)    # секрет авторизации
    created_at = Column(DateTime, default=_utcnow)


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    token_hash = Column(String, unique=True, index=True, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    revoked = Column(Integer, default=0)
    created_at = Column(DateTime, default=_utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id = Column(Integer, primary_key=True, autoincrement=True)
    actor_id = Column(String, index=True, nullable=False)
    action = Column(String, nullable=False)
    subject = Column(String, nullable=True)
    created_at = Column(DateTime, default=_utcnow)


# ---------- дозы и верификация ----------

class Dose(Base):
    __tablename__ = "doses"
    # Составной индекс: расписьание и история тянут дозы пациента
    # с сортировкой по времени — без него полный скан + сортировка.
    __table_args__ = (Index("ix_doses_patient_created", "patient_id", "created_at"),)

    id = Column(String, primary_key=True)
    device_id = Column(String, index=True, default="dev-001")
    patient_id = Column(String, ForeignKey("users.id"), index=True, nullable=True)
    expected_pill_type = Column(String, nullable=True)
    compartment = Column(Integer, default=0)
    scheduled_at = Column(DateTime, nullable=True)
    # Точка расписания (medications.id): без неё две таблетки на одно время
    # «подтверждаются» одновременно — доза знает только время.
    schedule_id = Column(String, nullable=True, index=True)
    status = Column(String, default="pending", index=True)
    created_at = Column(DateTime, default=_utcnow)


class VerificationSession(Base):
    __tablename__ = "verification_sessions"

    id = Column(String, primary_key=True)
    dose_id = Column(String, ForeignKey("doses.id"), index=True, nullable=False)
    device_id = Column(String, index=True, default="")
    window_sec = Column(Float, default=60.0)
    status = Column(String, default="open")
    verdict = Column(String, nullable=True)
    confidence = Column(Float, nullable=True)
    reasons = Column(JSON, default=list)
    clip_path = Column(String, nullable=True)
    started_at = Column(DateTime, default=_utcnow)
    ended_at = Column(DateTime, nullable=True)

    events = relationship(
        "SessionEvent", back_populates="session", cascade="all, delete-orphan"
    )


class SessionEvent(Base):
    __tablename__ = "session_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String, ForeignKey("verification_sessions.id"), index=True)
    type = Column(String, nullable=False)
    ts = Column(Float, nullable=False)
    payload = Column(JSON, default=dict)
    created_at = Column(DateTime, default=_utcnow)

    session = relationship("VerificationSession", back_populates="events")


def init_db() -> None:
    Base.metadata.create_all(engine)
    if _is_sqlite:
        # лёгкая миграция для уже существующих локальных БД
        from sqlalchemy import text

        with engine.begin() as connection:
            columns = {row[1] for row in connection.execute(text("PRAGMA table_info(users)"))}
            if "email" not in columns:
                connection.execute(text("ALTER TABLE users ADD COLUMN email VARCHAR"))
            if "google_sub" not in columns:
                connection.execute(text("ALTER TABLE users ADD COLUMN google_sub VARCHAR"))
            if "phone" not in columns:
                connection.execute(text("ALTER TABLE users ADD COLUMN phone VARCHAR"))
            for column, ddl in {
                "first_name": "VARCHAR",
                "last_name": "VARCHAR",
                "email_verified": "INTEGER DEFAULT 0",
                "is_active": "INTEGER DEFAULT 1",
                "last_login_at": "DATETIME",
                "failed_logins": "INTEGER DEFAULT 0",
                "failed_logins_at": "DATETIME",
                "birth_date": "VARCHAR DEFAULT ''",
            }.items():
                if column not in columns:
                    connection.execute(text(f"ALTER TABLE users ADD COLUMN {column} {ddl}"))

            _migrate_medication_schedules(connection, text)

            dose_columns = {row[1] for row in connection.execute(text("PRAGMA table_info(doses)"))}
            if dose_columns and "schedule_id" not in dose_columns:
                connection.execute(text("ALTER TABLE doses ADD COLUMN schedule_id VARCHAR"))


def _migrate_medication_schedules(connection, text) -> None:
    """Лекарство и расписание приёма — одна сущность.

    Досыпает колонки расписания в medications и переносит строки из
    отдельной таблицы schedules, после чего её удаляет.
    """
    med_columns = {row[1] for row in connection.execute(text("PRAGMA table_info(medications)"))}
    if not med_columns:
        return  # таблицы ещё нет — create_all создаст её сразу с колонками

    for column, ddl in {
        "mode": "VARCHAR DEFAULT 'times'",
        "times": "JSON DEFAULT '[]'",
        "interval_hours": "FLOAT",
        "anchor_time": "VARCHAR DEFAULT '08:00'",
        "specific": "JSON DEFAULT '[]'",
        "weekdays": "JSON DEFAULT '[]'",
        "start_date": "VARCHAR DEFAULT ''",
        "duration_days": "INTEGER DEFAULT 7",
        "note": "VARCHAR DEFAULT ''",
    }.items():
        if column not in med_columns:
            connection.execute(text(f"ALTER TABLE medications ADD COLUMN {column} {ddl}"))

    schedule_columns = {row[1] for row in connection.execute(text("PRAGMA table_info(schedules)"))}
    if not schedule_columns:
        return

    # Старые лекарства без расписания получают пустой список времён.
    connection.execute(
        text("UPDATE medications SET times = '[]' WHERE times IS NULL")
    )
    connection.execute(
        text("UPDATE medications SET specific = '[]' WHERE specific IS NULL")
    )

    connection.execute(
        text(
            """
            INSERT INTO medications
                (patient_id, name, dosage, mode, times, interval_hours, anchor_time,
                 specific, start_date, duration_days, note, active, created_at)
            SELECT patient_id, name, dosage, mode, times, interval_hours, anchor_time,
                   specific, start_date, duration_days, note, active, created_at
            FROM schedules
            WHERE active = 1
            """
        )
    )
    connection.execute(text("DROP TABLE schedules"))


def get_db():
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()
