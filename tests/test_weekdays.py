"""Дни недели в расписании: чекбоксы отсекают ненужные даты."""

from datetime import date, timedelta


def _setup(client, make_user):
    guardian = make_user("guardian")
    invite = client.post(
        "/api/v1/patients/invite",
        json={"first_name": "Пациент", "last_name": "Недели", "email": None},
        headers=guardian["headers"],
    )
    assert invite.status_code == 201, invite.text
    return guardian, invite.json()["patient_id"]


def _payload(**over):
    body = {
        "name": "Витамин D",
        "dosage": "1000 МЕ",
        "mode": "times",
        "times": ["09:00"],
        "weekdays": [],
        "start_date": date.today().isoformat(),
        "duration_days": 14,
        "note": "",
    }
    body.update(over)
    return body


def _dow(iso_date: str) -> int:
    return date.fromisoformat(iso_date).weekday()


def test_empty_weekdays_means_every_day(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    created = client.post(
        f"/api/v1/patients/{pid}/medications", json=_payload(), headers=headers
    )
    assert created.status_code == 201, created.text
    assert created.json()["weekdays"] == []

    items = client.get(
        f"/api/v1/patients/{pid}/schedule?days=7", headers=headers
    ).json()
    # 14-дневный курс × 1 приём в день = 7 точек в первые 7 дней
    assert len(items) == 7


def test_weekdays_filter_out_unselected_days(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    # только понедельник и пятница
    created = client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(weekdays=[0, 4]),
        headers=headers,
    )
    assert created.status_code == 201, created.text
    assert created.json()["weekdays"] == [0, 4]

    items = client.get(
        f"/api/v1/patients/{pid}/schedule?days=14", headers=headers
    ).json()
    assert items, "должны быть точки расписания"
    dows = {_dow(i["at"][:10]) for i in items}
    assert dows <= {0, 4}, f"попали не в выбранные дни: {dows}"
    # за 14 дней обе выбранные недели встречаются
    assert dows == {0, 4}


def test_every_single_weekday(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    for day in range(7):
        client.post(
            f"/api/v1/patients/{pid}/medications",
            json=_payload(weekdays=[day]),
            headers=headers,
        )
        items = client.get(
            f"/api/v1/patients/{pid}/schedule?days=14", headers=headers
        ).json()
        # 14 дней курса, приём только в выбранный день → ровно 2 раза
        assert len(items) == 2, f"день {day}: ожидалось 2, получено {len(items)}"
        assert {_dow(i["at"][:10]) for i in items} == {day}
        # чистим, чтобы следующий круг не наслаивался
        for m in client.get(
            f"/api/v1/patients/{pid}/medications", headers=headers
        ).json():
            client.delete(
                f"/api/v1/patients/{pid}/medications/{m['id']}", headers=headers
            )


def test_weekdays_apply_to_interval_mode(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    created = client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(
            mode="interval",
            times=[],
            weekdays=[1, 3, 5],
            interval_hours=8,
            anchor_time="07:00",
            duration_days=14,
        ),
        headers=headers,
    )
    assert created.status_code == 201, created.text

    items = client.get(
        f"/api/v1/patients/{pid}/schedule?days=14", headers=headers
    ).json()
    dows = {_dow(i["at"][:10]) for i in items}
    assert dows and dows <= {1, 3, 5}, f"попали не в выбранные дни: {dows}"


def test_weekdays_validation(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]

    assert client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(weekdays=[7]),
        headers=headers,
    ).status_code == 422
    assert client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(weekdays=[-1]),
        headers=headers,
    ).status_code == 422
    assert client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(weekdays=[0, 1, 2, 3, 4, 5, 6, 0]),
        headers=headers,
    ).status_code == 422


def test_weekdays_deduplicated_and_sorted(client, make_user):
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    created = client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(weekdays=[6, 0, 6]),
        headers=headers,
    )
    assert created.status_code == 201, created.text
    assert created.json()["weekdays"] == [0, 6]


def test_course_length_in_days_still_works(client, make_user):
    """Длительность в днях не сломалась после появления дней недели."""
    guardian, pid = _setup(client, make_user)
    headers = guardian["headers"]
    created = client.post(
        f"/api/v1/patients/{pid}/medications",
        json=_payload(duration_days=3, weekdays=[0]),
        headers=headers,
    )
    assert created.status_code == 201, created.text
    assert created.json()["duration_days"] == 3
