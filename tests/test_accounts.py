"""Аккаунты: переименование, email, дата рождения, удаление."""

import uuid
from datetime import date, timedelta


def _register(client, make_user, prefix="acc"):
    return make_user("guardian", prefix=prefix)


def test_rename_own_account(client, make_user):
    user = make_user("guardian")
    new_name = "renamed_" + uuid.uuid4().hex[:8]
    response = client.patch(
        "/api/v1/account",
        json={"username": new_name},
        headers=user["headers"],
    )
    assert response.status_code == 200, response.text
    assert response.json()["username"] == new_name


def test_rename_rejects_bad_username(client, make_user):
    user = make_user("guardian")
    for bad in ["ab", "плохое_имя", "x" * 65, "с пробелом"]:
        response = client.patch(
            "/api/v1/account", json={"username": bad}, headers=user["headers"]
        )
        assert response.status_code in (400, 422), (bad, response.text)


def test_rename_rejects_duplicate(client, make_user):
    first = make_user("guardian")
    second = make_user("guardian")
    taken = second["username"]
    response = client.patch(
        "/api/v1/account", json={"username": taken}, headers=first["headers"]
    )
    assert response.status_code == 409


def test_set_and_clear_email(client, make_user):
    user = make_user("guardian")

    set_response = client.patch(
        "/api/v1/account",
        json={"email": "New.Box@Example.COM"},
        headers=user["headers"],
    )
    assert set_response.status_code == 200, set_response.text
    assert set_response.json()["email"] == "new.box@example.com"
    # смена email сбрасывает подтверждение
    assert set_response.json()["email_verified"] is False

    clear_response = client.patch(
        "/api/v1/account", json={"email": ""}, headers=user["headers"]
    )
    assert clear_response.status_code == 200, clear_response.text
    assert clear_response.json()["email"] is None


def test_email_none_means_untouched(client, make_user):
    user = make_user("guardian")
    keep = f"keep_{uuid.uuid4().hex[:8]}@example.com"
    client.patch(
        "/api/v1/account",
        json={"email": keep},
        headers=user["headers"],
    )
    response = client.patch(
        "/api/v1/account",
        json={"first_name": "Иван", "email": None},
        headers=user["headers"],
    )
    assert response.status_code == 200, response.text
    assert response.json()["email"] == keep
    assert response.json()["first_name"] == "Иван"


def test_email_validation_and_duplicate(client, make_user):
    user = make_user("guardian")

    assert client.patch(
        "/api/v1/account", json={"email": "not-an-email"}, headers=user["headers"]
    ).status_code == 400
    # email уникален в базе — берём существующий чужой
    from backend.app.db import SessionLocal, User

    db = SessionLocal()
    try:
        row = (
            db.query(User)
            .filter(User.id != user["user_id"], User.email.isnot(None))
            .first()
        )
        assert row is not None, "нужен второй пользователь с email"
        taken_email = row.email
    finally:
        db.close()
    assert client.patch(
        "/api/v1/account", json={"email": taken_email}, headers=user["headers"]
    ).status_code == 409


def test_set_and_clear_birth_date(client, make_user):
    user = make_user("guardian")
    born = (date.today() - timedelta(days=40 * 365)).isoformat()

    set_response = client.patch(
        "/api/v1/account", json={"birth_date": born}, headers=user["headers"]
    )
    assert set_response.status_code == 200, set_response.text
    assert set_response.json()["birth_date"] == born

    clear_response = client.patch(
        "/api/v1/account", json={"birth_date": ""}, headers=user["headers"]
    )
    assert clear_response.status_code == 200, clear_response.text
    assert clear_response.json()["birth_date"] == ""


def test_birth_date_validation(client, make_user):
    user = make_user("guardian")
    tomorrow = (date.today() + timedelta(days=1)).isoformat()

    assert client.patch(
        "/api/v1/account", json={"birth_date": tomorrow}, headers=user["headers"]
    ).status_code == 400
    assert client.patch(
        "/api/v1/account", json={"birth_date": "31.12.1990"}, headers=user["headers"]
    ).status_code == 400
    assert client.patch(
        "/api/v1/account", json={"birth_date": "1800-01-01"}, headers=user["headers"]
    ).status_code == 400


def _setup_patient(client, make_user):
    guardian = make_user("guardian")
    invite = client.post(
        "/api/v1/patients/invite",
        json={"first_name": "Пациент", "last_name": "Тест", "email": None},
        headers=guardian["headers"],
    )
    assert invite.status_code == 201, invite.text
    return guardian, invite.json()["patient_id"]


def test_guardian_renames_patient(client, make_user):
    guardian, pid = _setup_patient(client, make_user)
    new_name = "grandma_" + uuid.uuid4().hex[:8]
    response = client.patch(
        f"/api/v1/patients/{pid}",
        json={"username": new_name, "birth_date": "1954-03-09"},
        headers=guardian["headers"],
    )
    assert response.status_code == 200, response.text
    profile = response.json()
    assert profile["username"] == new_name
    assert profile["birth_date"] == "1954-03-09"


def test_guardian_clears_patient_email(client, make_user):
    guardian, pid = _setup_patient(client, make_user)
    client.patch(
        f"/api/v1/patients/{pid}",
        json={"email": "patient@example.com"},
        headers=guardian["headers"],
    )
    cleared = client.patch(
        f"/api/v1/patients/{pid}", json={"email": ""}, headers=guardian["headers"]
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["email"] is None


def test_guardian_cannot_edit_other_patient(client, make_user):
    guardian, pid = _setup_patient(client, make_user)
    stranger = make_user("guardian")
    assert client.patch(
        f"/api/v1/patients/{pid}",
        json={"username": "hacker"},
        headers=stranger["headers"],
    ).status_code == 403


def test_guardian_cannot_edit_self_via_patient_endpoint(client, make_user):
    guardian = make_user("guardian")
    response = client.patch(
        f"/api/v1/patients/{guardian['user_id']}",
        json={"username": "self_rename"},
        headers=guardian["headers"],
    )
    # себя править через /patients/{id} нельзя — только через «Мой аккаунт»
    assert response.status_code in (400, 403)


def test_delete_patient_removes_all_data(client, make_user):
    guardian, pid = _setup_patient(client, make_user)
    headers = guardian["headers"]

    client.post(
        f"/api/v1/patients/{pid}/medications",
        json={"name": "Амоксициллин", "mode": "times", "times": ["08:00"]},
        headers=headers,
    )
    client.post("/api/v1/doses", json={"patient_id": pid}, headers=headers)

    assert client.get(
        f"/api/v1/patients/{pid}/medications", headers=headers
    ).json() != []

    deleted = client.delete(f"/api/v1/patients/{pid}", headers=headers)
    assert deleted.status_code == 200, deleted.text

    # аккаунт и все данные ушли: доступа больше — 403, самого пациента нет — 404
    assert client.get(
        f"/api/v1/patients/{pid}", headers=headers
    ).status_code in (403, 404)
    assert client.get(
        f"/api/v1/patients/{pid}/medications", headers=headers
    ).status_code in (403, 404)
    remaining = [
        p for p in client.get("/api/v1/patients", headers=headers).json()
        if p["user_id"] == pid
    ]
    assert remaining == []


def test_stranger_cannot_delete_patient(client, make_user):
    guardian, pid = _setup_patient(client, make_user)
    stranger = make_user("guardian")
    assert client.delete(
        f"/api/v1/patients/{pid}", headers=stranger["headers"]
    ).status_code == 403


def test_delete_own_account(client, make_user):
    user = make_user("guardian")
    headers = user["headers"]

    assert client.get("/api/v1/account", headers=headers).status_code == 200

    deleted = client.delete("/api/v1/account", headers=headers)
    assert deleted.status_code == 200, deleted.text

    # токен уничтожен вместе с аккаунтом
    assert client.get("/api/v1/account", headers=headers).status_code in (401, 403)
