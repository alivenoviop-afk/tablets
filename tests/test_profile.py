"""Профиль пациента: ссылка, лекарства, история доз."""


def _setup(client, make_user):
    guardian = make_user("guardian")
    invite = client.post(
        "/api/v1/patients/invite",
        json={"first_name": "Пациент", "last_name": "Тестов", "email": None},
        headers=guardian["headers"],
    )
    assert invite.status_code == 201, invite.text
    patient_id = invite.json()["patient_id"]
    return guardian, patient_id


def test_guardian_reads_patient_profile(client, make_user):
    guardian, patient_id = _setup(client, make_user)
    response = client.get(f"/api/v1/patients/{patient_id}", headers=guardian["headers"])
    assert response.status_code == 200, response.text
    profile = response.json()
    assert profile["user_id"] == patient_id
    assert profile["first_name"] == "Пациент"
    assert profile["last_name"] == "Тестов"


def test_reissue_invite_gives_new_link(client, make_user):
    guardian, patient_id = _setup(client, make_user)
    first = client.post(
        f"/api/v1/patients/{patient_id}/invite", headers=guardian["headers"]
    ).json()
    second = client.post(
        f"/api/v1/patients/{patient_id}/invite", headers=guardian["headers"]
    ).json()
    assert first["invite_url"] != second["invite_url"]
    assert "/api/v1/invite/" in second["invite_url"]


def test_medications_crud(client, make_user):
    guardian, patient_id = _setup(client, make_user)
    headers = guardian["headers"]

    created = client.post(
        f"/api/v1/patients/{patient_id}/medications",
        json={
            "name": "Амоксициллин",
            "dosage": "500 мг",
            "mode": "times",
            "times": ["08:00", "20:00"],
            "duration_days": 5,
            "note": "после еды",
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    med_id = body["id"]
    # лекарство несёт своё расписание — это одна запись
    assert body["times"] == ["08:00", "20:00"]
    assert body["duration_days"] == 5

    updated = client.patch(
        f"/api/v1/patients/{patient_id}/medications/{med_id}",
        json={
            "name": "Амоксициллин",
            "dosage": "250 мг",
            "mode": "times",
            "times": ["09:00"],
            "duration_days": 3,
            "note": "",
        },
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["dosage"] == "250 мг"
    assert updated.json()["times"] == ["09:00"]
    assert updated.json()["duration_days"] == 3

    assert client.delete(
        f"/api/v1/patients/{patient_id}/medications/{med_id}", headers=headers
    ).status_code == 200
    meds = client.get(
        f"/api/v1/patients/{patient_id}/medications", headers=headers
    ).json()
    assert meds == []


def test_patient_doses_listed_for_guardian(client, make_user):
    guardian, patient_id = _setup(client, make_user)
    dose = client.post(
        "/api/v1/doses",
        json={"patient_id": patient_id},
        headers=guardian["headers"],
    )
    assert dose.status_code == 201
    doses = client.get(
        f"/api/v1/patients/{patient_id}/doses", headers=guardian["headers"]
    ).json()
    assert any(d["id"] == dose.json()["id"] for d in doses)


def test_stranger_cannot_open_profile(client, make_user):
    guardian, patient_id = _setup(client, make_user)
    stranger = make_user("guardian")
    assert client.get(
        f"/api/v1/patients/{patient_id}", headers=stranger["headers"]
    ).status_code == 403
