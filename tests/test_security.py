"""Пакет A: закрытие дыр безопасности.

- пациент в организации не читает чужие данные;
- блокировка входа истекает (не DoS);
- слабые секреты блокируют запуск;
- роль в OAuth-старте валидируется;
- MAGIC_DEMO=false не выдаёт ссылку входа;
- rate limiting работает при включённом флаге.
"""

from datetime import timedelta

import pytest

from backend.app.config import WEAK_SECRETS, Settings
from backend.app.db import SessionLocal, User
from backend.app.main import _utcnow

# ---------- дыра RBAC: пациент читал всех пациентов клиники ----------

def _make_org_with_two_patients(client, make_user):
    admin = make_user("patient", "sec-admin")
    org = client.post(
        "/api/v1/organizations",
        json={"name": "Клиника Безопасности"},
        headers=admin["headers"],
    ).json()
    patient_a = make_user("patient", "sec-pa")
    patient_b = make_user("patient", "sec-pb")
    for p in (patient_a, patient_b):
        assert client.post(
            f"/api/v1/organizations/{org['id']}/members",
            json={"username": p["username"], "role": "patient"},
            headers=admin["headers"],
        ).status_code == 201
    return admin, org, patient_a, patient_b


def test_org_patient_cannot_read_other_patients(client, make_user):
    _, _, patient_a, patient_b = _make_org_with_two_patients(client, make_user)

    # раньше can_view_patient пропускал любого члена организации
    assert client.get(
        f"/api/v1/patients/{patient_b['user_id']}", headers=patient_a["headers"]
    ).status_code == 403
    assert client.get(
        f"/api/v1/patients/{patient_b['user_id']}/medications",
        headers=patient_a["headers"],
    ).status_code == 403
    assert client.get(
        f"/api/v1/patients/{patient_b['user_id']}/schedule",
        headers=patient_a["headers"],
    ).status_code == 403
    # удалить чужой аккаунт тоже нельзя
    assert client.delete(
        f"/api/v1/patients/{patient_b['user_id']}", headers=patient_a["headers"]
    ).status_code == 403

    # а список доз содержит только собственные
    doses = client.get("/api/v1/doses", headers=patient_a["headers"]).json()
    assert all(
        d["patient_id"] in (None, patient_a["user_id"]) for d in doses
    )


def test_org_patient_sees_only_self_in_list(client, make_user):
    _, org, patient_a, patient_b = _make_org_with_two_patients(client, make_user)
    listed = client.get(
        f"/api/v1/organizations/{org['id']}/patients", headers=patient_a["headers"]
    )
    # пациент не имеет права читать состав организации
    assert listed.status_code in (200, 403)
    if listed.status_code == 200:
        ids = {p["user_id"] for p in listed.json()}
        assert patient_b["user_id"] not in ids


def test_staff_still_manages_org_patients(client, make_user):
    """Регресс: закрытие дыры не должно сломать работу персонала."""
    admin, org, patient_a, _ = _make_org_with_two_patients(client, make_user)
    staff = make_user("patient", "sec-staff")
    assert client.post(
        f"/api/v1/organizations/{org['id']}/members",
        json={"username": staff["username"], "role": "staff"},
        headers=admin["headers"],
    ).status_code == 201

    assert client.get(
        f"/api/v1/patients/{patient_a['user_id']}", headers=staff["headers"]
    ).status_code == 200
    dose = client.post(
        "/api/v1/doses",
        json={"patient_id": patient_a["user_id"]},
        headers=staff["headers"],
    )
    assert dose.status_code == 201, dose.text


# ---------- блокировка входа истекает (раньше была вечной) ----------

def test_lockout_expires_after_window(client, make_user):
    user = make_user("guardian", "sec-lock")
    db = SessionLocal()
    try:
        row = db.query(User).filter(User.username == user["username"]).first()
        row.failed_logins = 5
        row.failed_logins_at = _utcnow() - timedelta(minutes=16)
        db.commit()
    finally:
        db.close()

    # серия старше окна — блокировка снята, вход по верному паролю проходит
    response = client.post(
        "/api/v1/auth/login",
        json={"username": user["username"], "password": "pass-1234"},
    )
    assert response.status_code == 200, response.text


def test_lockout_active_within_window(client, make_user):
    user = make_user("guardian", "sec-lock2")
    db = SessionLocal()
    try:
        row = db.query(User).filter(User.username == user["username"]).first()
        row.failed_logins = 5
        row.failed_logins_at = _utcnow()
        db.commit()
    finally:
        db.close()

    response = client.post(
        "/api/v1/auth/login",
        json={"username": user["username"], "password": "pass-1234"},
    )
    assert response.status_code == 429


# ---------- слабые секреты блокируют запуск ----------

def test_weak_secrets_rejected_in_google_mode():
    settings = Settings(
        auth_mode="google",
        jwt_secret="CHANGE-ME-access-secret",
        jwt_refresh_secret="CHANGE-ME-refresh-secret",
        google_client_id="x",
        google_client_secret="y",
    )
    with pytest.raises(RuntimeError) as exc:
        settings.validate_security()
    assert "JWT_SECRET" in str(exc.value)


def test_demo_mode_allows_default_secrets():
    settings = Settings(auth_mode="demo")
    settings.validate_security()  # не должно исключений


def test_strong_secrets_accepted():
    settings = Settings(
        auth_mode="google",
        jwt_secret="a" * 48,
        jwt_refresh_secret="b" * 48,
        google_client_id="x",
        google_client_secret="y",
    )
    settings.validate_security()
    assert "CHANGE-ME-access-secret" in WEAK_SECRETS


# ---------- роль в OAuth-старте ----------

def test_google_start_rejects_unknown_role(client):
    response = client.get("/api/v1/auth/google/start?role=unicorn")
    assert response.status_code == 400


def test_google_start_accepts_known_roles(client):
    for role in ("guardian", "patient", "org_admin", "staff"):
        response = client.get(f"/api/v1/auth/google/start?role={role}")
        assert response.status_code == 200, (role, response.text)


# ---------- MAGIC_DEMO=false не выдаёт ссылку входа ----------

def test_magic_link_not_leaked_when_demo_off(client):
    from backend.app.config import get_settings

    settings = get_settings()
    previous = settings.magic_demo
    settings.magic_demo = False
    try:
        response = client.post(
            "/api/v1/auth/email/start",
            json={"email": "nobody-leak@example.com", "role": "guardian"},
        )
        # SMTP не настроен → ссылка не выдаётся ни в каком виде
        assert response.status_code == 503, response.text
        assert "demo_link" not in response.text
    finally:
        settings.magic_demo = previous


# ---------- атомарная ротация refresh-токена ----------

def test_refresh_token_is_single_use_even_back_to_back(client, make_user):
    """Два последовательных rotate с одним токеном — пройдёт только первый.

    Ровно та же ветка, что и при конкурентных запросах: пока первый
    не закоммитил revoke, второй уже не должен получить валидную пару.
    """
    from fastapi import HTTPException

    from backend.app.auth import issue_token_pair, rotate_refresh
    from backend.app.db import SessionLocal

    user = make_user("guardian", "sec-rot")
    db = SessionLocal()
    try:
        _, refresh = issue_token_pair(db, user["user_id"])
        first = rotate_refresh(db, refresh)
        assert first[0]  # access выпущен

        try:
            rotate_refresh(db, refresh)
            raise AssertionError("повторный reuse refresh-токена прошёл")
        except HTTPException as exc:
            assert exc.status_code == 401
    finally:
        db.close()


# ---------- rate limiting ----------

def test_rate_limit_blocks_after_limit(client):
    from backend.app.config import get_settings

    settings = get_settings()
    previous = settings.rate_limit_enabled
    settings.rate_limit_enabled = True
    try:
        statuses = []
        for _ in range(25):
            statuses.append(
                client.post(
                    "/api/v1/auth/login",
                    json={"username": "no-such-user-rate", "password": "wrong-pass"},
                ).status_code
            )
        assert 429 in statuses, "лимитер не сработал"
        assert statuses.index(429) >= 20  # до лимита запросы проходили
    finally:
        settings.rate_limit_enabled = previous
