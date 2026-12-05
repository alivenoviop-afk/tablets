from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from .pipeline.fsm import EventType, Verdict
from .rbac import Role

# ---------- авторизация ----------

class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=128)
    email: str = Field(min_length=5, max_length=120)
    first_name: str = Field(default="", max_length=64)
    last_name: str = Field(default="", max_length=64)
    role: Role = Role.PATIENT
    org_name: str | None = Field(default=None, max_length=120)


class UserOut(BaseModel):
    id: str
    username: str
    role: Role


class RegisterOut(BaseModel):
    id: str
    username: str
    role: Role
    email: str
    demo_link: str | None = None


class LoginIn(BaseModel):
    username: str
    password: str


class DemoLoginIn(BaseModel):
    """MVP без авторизации: вход одной кнопкой."""

    role: str = "guardian"


class TokenOut(BaseModel):
    token: str
    user_id: str
    username: str
    role: Role
    org_id: str | None = None
    email: str | None = None
    email_verified: bool = False
    display_name: str = ""
    patients: list[str] = Field(default_factory=list)


class AccountOut(BaseModel):
    id: str
    username: str
    email: str | None
    role: Role
    org_id: str | None
    first_name: str
    last_name: str
    display_name: str
    birth_date: str
    email_verified: bool
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None

    model_config = {"from_attributes": True}


class AccountUpdate(BaseModel):
    """Правка аккаунта.

    None  — поле не трогаем;
    ""    — очищаем (для email и даты рождения);
    значение — записываем.
    """

    username: str | None = Field(default=None, min_length=3, max_length=64)
    first_name: str | None = Field(default=None, max_length=64)
    last_name: str | None = Field(default=None, max_length=64)
    display_name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=120)
    birth_date: str | None = Field(default=None, max_length=10)


# ---------- организации и связи ----------

class OrgCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class OrgOut(BaseModel):
    id: str
    name: str


class OrgMemberAdd(BaseModel):
    username: str
    role: Role = Role.STAFF


class OrgMemberOut(BaseModel):
    user_id: str
    username: str
    role: Role
    org_id: str


class LinkCreate(BaseModel):
    patient_username: str


class DeviceCreate(BaseModel):
    device_id: str = Field(min_length=1, max_length=64)
    patient_id: str


class DeviceOut(BaseModel):
    id: str
    device_id: str
    patient_id: str

    model_config = {"from_attributes": True}


# ---------- дозы и сессии ----------

class DoseCreate(BaseModel):
    device_id: str | None = None
    compartment: int = Field(default=0, ge=0, le=11)
    scheduled_at: datetime | None = None
    # точка расписания: шлём как id (int) или строку — принимаем оба
    schedule_id: int | str | None = None
    patient_id: str | None = None
    expected_pill_type: str | None = Field(default=None, max_length=64)


class DoseOut(BaseModel):
    id: str
    device_id: str
    patient_id: str | None
    expected_pill_type: str | None
    compartment: int
    scheduled_at: datetime | None
    status: str

    model_config = {"from_attributes": True}


class SessionCreate(BaseModel):
    dose_id: str
    window_sec: float = Field(default=60.0, gt=0, le=300)


class EventIn(BaseModel):
    type: EventType
    ts: float = Field(default=0.0, ge=0.0)
    payload: dict = Field(default_factory=dict)


class SessionOut(BaseModel):
    id: str
    dose_id: str
    status: str
    verdict: Verdict | None = None
    confidence: float | None = None
    reasons: list[str] = Field(default_factory=list)
    started_at: datetime
    ended_at: datetime | None = None

    model_config = {"from_attributes": True}


class FrameIn(BaseModel):
    image_b64: str = Field(min_length=16)
    ts: float = Field(default=0.0, ge=0.0)


class FrameOut(BaseModel):
    available: bool
    reason: str | None = None
    events: list[str] = Field(default_factory=list)
    verdict: Verdict | None = None
    confidence: float | None = None
    reasons: list[str] = Field(default_factory=list)


class PatientInviteIn(BaseModel):
    first_name: str = Field(default="", max_length=64)
    last_name: str = Field(default="", max_length=64)
    email: str | None = Field(default=None, max_length=120)


class PatientInviteOut(BaseModel):
    patient_id: str
    username: str
    invite_url: str
    expires_at: datetime


class PatientProfileOut(BaseModel):
    user_id: str
    username: str
    email: str | None
    display_name: str
    first_name: str
    last_name: str
    birth_date: str
    created_at: datetime
    last_login_at: datetime | None
    email_verified: bool
    is_active: bool


class MedicationIn(BaseModel):
    """Лекарство вместе со своим расписанием приёма."""

    name: str = Field(min_length=1, max_length=120)
    dosage: str = Field(default="", max_length=60)
    mode: str = Field(default="times", pattern="^(times|interval|specific)$")
    times: list[str] = Field(default_factory=list)          # "ЧЧ:ММ"
    # Дни недели курса: 0 = понедельник … 6 = воскресенье. Пусто = каждый день.
    weekdays: list[int] = Field(default_factory=list)
    interval_hours: float | None = Field(default=None, gt=0, le=168)
    anchor_time: str = Field(default="08:00", max_length=5)
    specific: list[str] = Field(default_factory=list)       # ISO "YYYY-MM-DDTHH:MM"
    start_date: str = Field(default="", max_length=10)      # YYYY-MM-DD
    duration_days: int = Field(default=7, ge=1, le=366)
    note: str = Field(default="", max_length=240)

    @field_validator("weekdays")
    @classmethod
    def _check_weekdays(cls, value: list[int]) -> list[int]:
        if len(value) > 7 or any(v < 0 or v > 6 for v in value):
            raise ValueError("дни недели задаются числами от 0 до 6")
        # без дублей и по возрастанию — чтобы форма и API совпадали
        return sorted(set(value))


class MedicationOut(BaseModel):
    id: int
    patient_id: str
    name: str
    dosage: str
    mode: str
    times: list[str]
    weekdays: list[int]
    interval_hours: float | None
    anchor_time: str
    specific: list[str]
    start_date: str
    duration_days: int
    note: str
    active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class OccurrenceOut(BaseModel):
    """Одна точка расписания: когда именно и что с ней."""

    schedule_id: int
    name: str
    dosage: str
    note: str = ""
    at: datetime
    status: str  # upcoming | due | taken | missed | suspicious
    dose_id: str | None = None


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=10)
    auth: str = Field(min_length=5)


class PushSubscribeIn(BaseModel):
    endpoint: str = Field(min_length=20, max_length=2048)
    keys: PushKeys


class PushStatusOut(BaseModel):
    enabled: bool
    vapid_public_key: str = ""
    lead_minutes: int = 0
    subscriptions: int = 0


class EmailStartIn(BaseModel):
    email: str = Field(min_length=5, max_length=120)
    role: Role = Role.GUARDIAN


class SignupIn(BaseModel):
    email: str = Field(min_length=5, max_length=120)
    role: Role = Role.GUARDIAN
    org_name: str | None = Field(default=None, max_length=120)
    display_name: str = Field(default="", max_length=120)


class EmailStartOut(BaseModel):
    sent: bool
    demo_link: str | None = None


class GoogleStartOut(BaseModel):
    url: str
    demo: bool = False


class HealthOut(BaseModel):
    status: str
    auth_mode: str
    device_id: str
    bus_connected: bool
    offline_queue: int
    active_sessions: int
    users: int
    # диагностика часового пояса сервера: расписание живёт в локальном времени
    server_time: str = ""
    server_tz: str = ""
