"""Сквозной сценарий: регистрация -> доза -> виртуальная выдача -> вердикт."""

NORMAL_CHAIN = [
    ("pill_in_hand", 0.4),
    ("hand_to_mouth", 1.1),
    ("mouth_open", 1.3),
    ("swallow", 1.9),
    ("pill_gone", 2.2),
]


def test_health_without_token(client):
    body = client.get("/api/v1/health").json()
    assert body["status"] == "ok"
    assert body["bus_connected"] is True


def test_endpoints_require_token(client):
    assert client.get("/api/v1/doses").status_code == 401
    assert client.post("/api/v1/doses", json={}).status_code == 401


def test_normal_flow_through_api(client, make_user):
    patient = make_user("patient")
    headers = patient["headers"]

    dose = client.post("/api/v1/doses", json={}, headers=headers)
    assert dose.status_code == 201, dose.text

    session = client.post(
        f"/api/v1/doses/{dose.json()['id']}/dispense", headers=headers
    )
    assert session.status_code == 202, session.text
    sid = session.json()["id"]

    for event_type, ts in NORMAL_CHAIN:
        response = client.post(
            f"/api/v1/sessions/{sid}/events",
            json={"type": event_type, "ts": ts},
            headers=headers,
        )
        assert response.status_code == 200, response.text

    result = client.post(f"/api/v1/sessions/{sid}/finalize", headers=headers).json()
    assert result["verdict"] == "taken"
    assert result["status"] == "closed"
    assert result["confidence"] >= 0.9


def test_cheat_flow_through_api(client, make_user):
    patient = make_user("patient")
    headers = patient["headers"]

    dose_id = client.post("/api/v1/doses", json={}, headers=headers).json()["id"]
    session = client.post(f"/api/v1/doses/{dose_id}/dispense", headers=headers).json()
    sid = session["id"]

    for event_type, ts in [
        ("pill_in_hand", 0.4),
        ("hand_to_mouth", 1.1),
        ("pill_remaining", 2.0),
    ]:
        response = client.post(
            f"/api/v1/sessions/{sid}/events",
            json={"type": event_type, "ts": ts},
            headers=headers,
        )
        assert response.status_code == 200, response.text

    result = client.post(f"/api/v1/sessions/{sid}/finalize", headers=headers).json()
    assert result["verdict"] == "suspicious"
    assert "PILL_REMAINING" in result["reasons"]


def test_dispense_is_idempotent_for_session(client, make_user):
    """Повторный dispense не открывает вторую сессию (дедупликация по dose_id)."""
    patient = make_user("patient")
    headers = patient["headers"]

    dose_id = client.post("/api/v1/doses", json={}, headers=headers).json()["id"]
    first = client.post(f"/api/v1/doses/{dose_id}/dispense", headers=headers).json()
    second = client.post(f"/api/v1/doses/{dose_id}/dispense", headers=headers).json()

    assert first["id"] == second["id"]


def test_virtual_dispenser_reports_offline_queue(client, make_user):
    patient = make_user("patient")
    dose_id = client.post(
        "/api/v1/doses", json={}, headers=patient["headers"]
    ).json()["id"]
    client.post(f"/api/v1/doses/{dose_id}/dispense", headers=patient["headers"])
    health = client.get("/api/v1/health").json()
    assert health["offline_queue"] == 0


def test_pill_type_mismatch_through_api(client, make_user):
    """Ожидаемый тип из дозы сверяется с распознанным типом."""
    patient = make_user("patient")
    headers = patient["headers"]

    dose = client.post(
        "/api/v1/doses",
        json={"expected_pill_type": "white_round"},
        headers=headers,
    ).json()
    assert dose["expected_pill_type"] == "white_round"

    session = client.post(f"/api/v1/doses/{dose['id']}/dispense", headers=headers).json()
    sid = session["id"]

    for event_type, ts, payload in [
        ("pill_in_hand", 0.4, {}),
        ("pill_type", 0.5, {"label": "red_capsule", "confidence": 0.9}),
        ("hand_to_mouth", 1.1, {}),
        ("swallow", 1.9, {}),
        ("pill_gone", 2.2, {}),
    ]:
        response = client.post(
            f"/api/v1/sessions/{sid}/events",
            json={"type": event_type, "ts": ts, "payload": payload},
            headers=headers,
        )
        assert response.status_code == 200, response.text

    result = client.post(f"/api/v1/sessions/{sid}/finalize", headers=headers).json()
    assert result["verdict"] == "suspicious"
    assert "PILL_TYPE_MISMATCH" in result["reasons"]


def test_face_cue_event_through_api(client, make_user):
    patient = make_user("patient")
    headers = patient["headers"]

    dose_id = client.post("/api/v1/doses", json={}, headers=headers).json()["id"]
    session = client.post(f"/api/v1/doses/{dose_id}/dispense", headers=headers).json()
    sid = session["id"]

    response = client.post(
        f"/api/v1/sessions/{sid}/events",
        json={"type": "lip_press", "ts": 0.5, "payload": {"score": 0.9}},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert "LIP_PRESS" in response.json()["reasons"]


def test_patients_endpoint_scopes_to_actor(client, make_user):
    guardian = make_user("guardian", "gp")
    stranger = make_user("guardian", "gs")
    patient = make_user("patient", "pp")

    client.post(
        "/api/v1/links",
        json={"patient_username": patient["username"]},
        headers=guardian["headers"],
    )

    mine = client.get("/api/v1/patients", headers=guardian["headers"]).json()
    assert any(p["user_id"] == patient["user_id"] for p in mine)

    # пациент видит только себя
    own = client.get("/api/v1/patients", headers=patient["headers"]).json()
    assert [p["user_id"] for p in own] == [patient["user_id"]]

    # чужой опекун не видит пациентов
    assert client.get("/api/v1/patients", headers=stranger["headers"]).json() == []


def test_frames_endpoint_is_protected_and_degrades(client, make_user):
    """Кадровый эндпоинт закрыт RBAC и корректно отвечает без ML-зависимостей."""
    patient = make_user("patient")
    stranger = make_user("guardian", "gf")
    payload = {"image_b64": "data:image/jpeg;base64,AAAA", "ts": 0.5}

    dose_id = client.post("/api/v1/doses", json={}, headers=patient["headers"]).json()["id"]
    session = client.post(
        f"/api/v1/doses/{dose_id}/dispense", headers=patient["headers"]
    ).json()

    assert (
        client.post(
            f"/api/v1/sessions/{session['id']}/frames",
            json=payload,
            headers=stranger["headers"],
        ).status_code
        == 403
    )

    response = client.post(
        f"/api/v1/sessions/{session['id']}/frames",
        json=payload,
        headers=patient["headers"],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["available"] in (True, False)
    assert isinstance(body["events"], list)
