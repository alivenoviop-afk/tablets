"""Смоук по реальному HTTP: вход -> доза -> виртуальная выдача -> вердикт."""

import uuid

import httpx

api = httpx.Client(base_url="http://127.0.0.1:8000", timeout=10)

name = "demo-" + uuid.uuid4().hex[:6]
api.post(
    "/api/v1/auth/register",
    json={"username": name, "password": "pass-1234", "role": "patient"},
).raise_for_status()
token = api.post(
    "/api/v1/auth/login", json={"username": name, "password": "pass-1234"}
).json()
headers = {"Authorization": "Bearer " + token["token"]}
print("login:", token["role"], "org:", token["org_id"])

dose = api.post("/api/v1/doses", json={}, headers=headers).json()
session = api.post(f"/api/v1/doses/{dose['id']}/dispense", headers=headers)
print("dispense:", session.status_code, session.json()["status"])
session_id = session.json()["id"]

chain = [
    ("pill_in_hand", 0.4),
    ("hand_to_mouth", 1.1),
    ("mouth_open", 1.3),
    ("swallow", 1.9),
    ("pill_gone", 2.2),
]
for event_type, ts in chain:
    response = api.post(
        f"/api/v1/sessions/{session_id}/events",
        json={"type": event_type, "ts": ts},
        headers=headers,
    )
    assert response.status_code == 200, response.text

final = api.post(f"/api/v1/sessions/{session_id}/finalize", headers=headers).json()
print("verdict:", final["verdict"], "| confidence:", final["confidence"], "| reasons:", final["reasons"])
print("dose status:", api.get("/api/v1/doses", headers=headers).json()[0]["status"])
