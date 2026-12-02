"""Тесты ролей: одиночный режим опекуна и корпоративная изоляция."""

GUARDIAN_SINGLE_RULE = "Только опекун в одиночном режиме"


def test_single_guardian_sees_only_his_patient(client, make_user):
    guardian = make_user("guardian", "g1")
    stranger = make_user("guardian", "g2")
    patient = make_user("patient", "p1")

    link = client.post(
        "/api/v1/links",
        json={"patient_username": patient["username"]},
        headers=guardian["headers"],
    )
    assert link.status_code == 201, link.text

    dose = client.post(
        "/api/v1/doses",
        json={"patient_id": patient["user_id"]},
        headers=guardian["headers"],
    )
    assert dose.status_code == 201, dose.text
    dose_id = dose.json()["id"]

    # чужой опекун не видит доз
    assert client.get("/api/v1/doses", headers=stranger["headers"]).json() == []
    assert (
        client.post(
            f"/api/v1/doses/{dose_id}/dispense", headers=stranger["headers"]
        ).status_code
        == 403
    )

    # свой опекун видит
    assert any(d["id"] == dose_id for d in client.get("/api/v1/doses", headers=guardian["headers"]).json())
    # пациент видит свою дозу
    assert any(d["id"] == dose_id for d in client.get("/api/v1/doses", headers=patient["headers"]).json())


def test_link_can_be_created_only_by_single_guardian(client, make_user):
    patient = make_user("patient", "p2")
    other_patient = make_user("patient", "p3")

    response = client.post(
        "/api/v1/links",
        json={"patient_username": patient["username"]},
        headers=other_patient["headers"],
    )
    assert response.status_code == 403
    assert GUARDIAN_SINGLE_RULE in response.json()["detail"]


def test_session_access_denied_to_stranger(client, make_user):
    guardian = make_user("guardian", "g3")
    stranger = make_user("guardian", "g4")
    patient = make_user("patient", "p4")

    client.post(
        "/api/v1/links",
        json={"patient_username": patient["username"]},
        headers=guardian["headers"],
    )
    dose_id = client.post(
        "/api/v1/doses",
        json={"patient_id": patient["user_id"]},
        headers=guardian["headers"],
    ).json()["id"]
    session = client.post(
        f"/api/v1/doses/{dose_id}/dispense", headers=guardian["headers"]
    ).json()

    assert (
        client.get(f"/api/v1/sessions/{session['id']}", headers=stranger["headers"]).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/sessions/{session['id']}/events",
            json={"type": "pill_in_hand", "ts": 0.1},
            headers=stranger["headers"],
        ).status_code
        == 403
    )


def test_corporate_org_isolation(client, make_user):
    admin_a = make_user("patient", "admin-a")
    admin_b = make_user("patient", "admin-b")
    staff_a = make_user("patient", "staff-a")
    staff_b = make_user("patient", "staff-b")
    patient_a = make_user("patient", "pat-a")

    org_a = client.post(
        "/api/v1/organizations",
        json={"name": "Клиника А"},
        headers=admin_a["headers"],
    ).json()
    org_b = client.post(
        "/api/v1/organizations",
        json={"name": "Клиника Б"},
        headers=admin_b["headers"],
    ).json()

    assert client.post(
        f"/api/v1/organizations/{org_a['id']}/members",
        json={"username": staff_a["username"], "role": "staff"},
        headers=admin_a["headers"],
    ).status_code == 201
    assert client.post(
        f"/api/v1/organizations/{org_a['id']}/members",
        json={"username": patient_a["username"], "role": "patient"},
        headers=admin_a["headers"],
    ).status_code == 201
    assert client.post(
        f"/api/v1/organizations/{org_b['id']}/members",
        json={"username": staff_b["username"], "role": "staff"},
        headers=admin_b["headers"],
    ).status_code == 201

    # staff А видит пациентов своей организации
    patients = client.get(
        f"/api/v1/organizations/{org_a['id']}/patients", headers=staff_a["headers"]
    ).json()
    assert any(p["user_id"] == patient_a["user_id"] for p in patients)

    # staff А создаёт дозу пациенту А
    dose = client.post(
        "/api/v1/doses",
        json={"patient_id": patient_a["user_id"]},
        headers=staff_a["headers"],
    )
    assert dose.status_code == 201, dose.text

    # staff А не прорывается в организацию Б
    assert client.get(
        f"/api/v1/organizations/{org_b['id']}/patients", headers=staff_a["headers"]
    ).status_code == 403

    # staff Б ничего не видит из организации А
    assert client.get("/api/v1/doses", headers=staff_b["headers"]).json() == []
    assert client.post(
        f"/api/v1/doses/{dose.json()['id']}/dispense", headers=staff_b["headers"]
    ).status_code == 403

    # добавлять членов может только администратор организации
    assert client.post(
        f"/api/v1/organizations/{org_a['id']}/members",
        json={"username": staff_b["username"], "role": "staff"},
        headers=staff_a["headers"],
    ).status_code == 403


def test_cannot_create_dose_for_foreign_patient(client, make_user):
    guardian = make_user("guardian", "g5")
    patient = make_user("patient", "p5")

    response = client.post(
        "/api/v1/doses",
        json={"patient_id": patient["user_id"]},
        headers=guardian["headers"],
    )
    assert response.status_code == 403
