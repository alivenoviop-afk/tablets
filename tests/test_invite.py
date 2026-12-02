"""Опекун создаёт пациента и даёт ссылку, по которой пациент входит."""

import uuid
from urllib.parse import urlsplit


def test_guardian_creates_patient_and_patient_enters_by_link(client, make_user):
    guardian = make_user("guardian")
    invite = client.post(
        "/api/v1/patients/invite",
        json={
            "first_name": "Иван",
            "last_name": "Петров",
            "email": f"patient-invite-{uuid.uuid4().hex[:8]}@example.com",
        },
        headers=guardian["headers"],
    )
    assert invite.status_code == 201, invite.text
    body = invite.json()
    assert "/api/v1/invite/" in body["invite_url"]

    # опекун видит созданного пациента
    patients = client.get("/api/v1/patients", headers=guardian["headers"]).json()
    assert any(p["user_id"] == body["patient_id"] for p in patients)

    # пациент переходит по ссылке и получает сессию
    parts = urlsplit(body["invite_url"])
    entered = client.get(parts.path, follow_redirects=False)
    assert entered.status_code == 307

    me = client.get("/api/v1/auth/me").json()
    assert me["role"] == "patient"
    assert me["user_id"] == body["patient_id"]

    # ссылка одноразовая
    assert client.get(parts.path, follow_redirects=False).status_code == 400


def test_patient_cannot_create_patient(client, make_user):
    patient = make_user("patient")
    response = client.post(
        "/api/v1/patients/invite",
        json={"first_name": "Тест"},
        headers=patient["headers"],
    )
    assert response.status_code == 403


def test_corporate_guardian_patient_joins_organization(client, make_user):
    admin = make_user("guardian")
    org = client.post(
        "/api/v1/organizations",
        json={"name": "Клиника инвайтов"},
        headers=admin["headers"],
    ).json()

    invite = client.post(
        "/api/v1/patients/invite",
        json={"first_name": "Орга", "last_name": "Пациент"},
        headers=admin["headers"],
    )
    assert invite.status_code == 201, invite.text
    patient_id = invite.json()["patient_id"]

    patients = client.get(
        f"/api/v1/organizations/{org['id']}/patients", headers=admin["headers"]
    ).json()
    assert any(p["user_id"] == patient_id for p in patients)
