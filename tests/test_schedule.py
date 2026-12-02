"""Расписание приёма: точные времена, интервал, точные даты, статусы."""

from datetime import date, datetime, timedelta


def _setup(client, make_user):
    guardian = make_user("guardian")
    invite = client.post(
        "/api/v1/patients/invite",
        json={"first_name": "Пациент", "last_name": "Распис", "email": None},
        headers=guardian["headers"],
    )
    assert invite.status_code == 201, invite.text
    return guardian, invite.json()["patient_id"]


def _payload(**over):
    body = {
        "name": "Амоксициллин",
        "dosage": "500 мг",
        "mode": "times",
        "times": ["08:00", "20:00"],
        "start_date": date.today().isoformat(),
        "duration_days": 3,
        "note": "после еды",
    }
    body.update(over)
    return body


def test_create_schedule_times_mode(client, make_user):
    guardian, pid = _setup(client, make_user)
    response = client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(),
        headers=guardian["headers"],
    )
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["mode"] == "times"
    assert data["times"] == ["08:00", "20:00"]
    assert data["duration_days"] == 3

    listed = client.get(
        f"/api/v1/patients/{pid}/medications", headers=guardian["headers"]
    ).json()
    assert len(listed) == 1


def test_schedule_validation(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]

    bad = client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(mode="times", times=["25:99"]),
        headers=headers,
    )
    assert bad.status_code == 422

    bad = client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(mode="interval", times=[], interval_hours=None),
        headers=headers,
    )
    assert bad.status_code == 422

    bad = client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(mode="specific", times=[], specific=["вчера"]),
        headers=headers,
    )
    assert bad.status_code == 422


def test_occurrences_times_mode(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    client.post(
        f"/api/v1/patients/{pid}/medications", json=_payload(), headers=headers
    )

    items = client.get(
        f"/api/v1/patients/{pid}/schedule?days=3", headers=headers
    ).json()
    # 3 дня курса × 2 времени = 6 точек
    assert len(items) == 6
    assert [i["at"][11:16] for i in items[:2]] == ["08:00", "20:00"]
    assert {i["name"] for i in items} == {"Амоксициллин"}
    assert all(i["status"] in {"upcoming", "due", "taken", "missed", "suspicious"} for i in items)


def test_occurrences_interval_mode(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(
            mode="interval",
            times=[],
            interval_hours=6,
            anchor_time="06:00",
            duration_days=1,
        ),
        headers=headers,
    )

    items = client.get(
        f"/api/v1/patients/{pid}/schedule?days=1", headers=headers
    ).json()
    # Курс 1 день: 06:00, 12:00, 18:00 (полночь — уже следующий день курса)
    assert [i["at"][11:16] for i in items] == ["06:00", "12:00", "18:00"]

    # Курс закончился — на второй день точек нет
    items2 = client.get(
        f"/api/v1/patients/{pid}/schedule?days=2", headers=headers
    ).json()
    assert len(items2) == 3


def test_occurrences_specific_dates(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    day = (date.today() + timedelta(days=1)).isoformat()
    client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(
            mode="specific",
            times=[],
            specific=[f"{day}T09:30", f"{day}T21:15"],
            duration_days=1,
        ),
        headers=headers,
    )

    items = client.get(
        f"/api/v1/patients/{pid}/schedule?days=3", headers=headers
    ).json()
    assert len(items) == 2
    assert [i["at"] for i in items] == [f"{day}T09:30:00", f"{day}T21:15:00"]
    assert all(i["status"] == "upcoming" for i in items)


def test_dose_marks_occurrence_taken(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    now = datetime.now()
    client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(
            mode="specific",
            times=[],
            specific=[now.replace(second=0, microsecond=0).isoformat()],
            duration_days=1,
        ),
        headers=headers,
    )

    dose = client.post(
        "/api/v1/doses", json={"patient_id": pid}, headers=headers
    )
    assert dose.status_code == 201

    items = client.get(
        f"/api/v1/patients/{pid}/schedule?days=1", headers=headers
    ).json()
    assert len(items) == 1
    assert items[0]["dose_id"] == dose.json()["id"]
    assert items[0]["status"] in {"due", "taken"}


def test_past_occurrence_without_dose_is_missed(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    past = (datetime.now() - timedelta(hours=5)).replace(second=0, microsecond=0)
    client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(
            mode="specific",
            times=[],
            specific=[past.isoformat()],
            duration_days=1,
        ),
        headers=headers,
    )

    items = client.get(
        f"/api/v1/patients/{pid}/schedule?days=1", headers=headers
    ).json()
    assert len(items) == 1
    assert items[0]["status"] == "missed"


def test_update_and_delete_schedule(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    created = client.post(
        f"/api/v1/patients/{pid}/medications", json=_payload(), headers=headers
    ).json()

    med_id = created["id"]
    updated = client.patch(
        f"/api/v1/patients/{pid}/medications/{med_id}",
        json=_payload(name="Ибупрофен", times=["09:00"], duration_days=5),
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Ибупрофен"
    assert updated.json()["times"] == ["09:00"]

    assert client.delete(
        f"/api/v1/patients/{pid}/medications/{med_id}", headers=headers
    ).status_code == 200
    assert client.get(
        f"/api/v1/patients/{pid}/medications", headers=headers
    ).json() == []


def test_patient_reads_own_schedule(client, make_user):
    patient = make_user("patient")
    headers = patient["headers"]
    client.post(
        "/api/v1/patients/" + patient["user_id"] + "/medications",
        json=_payload(),
        headers=headers,
    )

    items = client.get("/api/v1/schedule?days=3", headers=headers).json()
    assert len(items) == 6
    assert all(i["at"] for i in items)


def test_stranger_cannot_read_schedule(client, make_user):
    guardian, pid = _setup(client, make_user)
    stranger = make_user("guardian")
    assert client.get(
        f"/api/v1/patients/{pid}/schedule", headers=stranger["headers"]
    ).status_code == 403
    assert client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(),
        headers=stranger["headers"],
    ).status_code == 403
