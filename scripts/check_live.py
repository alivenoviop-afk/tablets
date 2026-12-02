"""Комплексная проверка живого сервера: сайты, API, ИИ, вердикты."""

import base64
import uuid

import cv2
import httpx
import numpy as np

BASE = "http://127.0.0.1:8000"
api = httpx.Client(base_url=BASE, timeout=15)


def make_user(role="patient", prefix="u"):
    name = f"{prefix}-{uuid.uuid4().hex[:8]}"
    api.post(
        "/api/v1/auth/register",
        json={"username": name, "password": "pass-1234", "role": role},
    ).raise_for_status()
    token = api.post(
        "/api/v1/auth/login", json={"username": name, "password": "pass-1234"}
    ).json()
    return token, {"Authorization": "Bearer " + token["token"]}


def check_sites():
    paths = ["/", "/guardian/", "/app.js", "/style.css", "/sw.js", "/manifest.json",
             "/icons/icon-192.png", "/icons/icon-512.png"]
    for path in paths:
        r = api.get(path)
        assert r.status_code == 200, f"{path}: {r.status_code}"
    print("Сайты: все 200 (пациент, опекун, PWA-ресурсы)")


def check_normal():
    _, h = make_user()
    dose = api.post("/api/v1/doses", json={}, headers=h).json()
    session = api.post(f"/api/v1/doses/{dose['id']}/dispense", headers=h).json()
    sid = session["id"]
    for name, ts in [("pill_in_hand", .4), ("pill_type", .5), ("hand_to_mouth", 1.1),
                     ("mouth_open", 1.3), ("swallow", 1.9), ("pill_gone", 2.2)]:
        payload = {"label": "white_round"} if name == "pill_type" else {}
        r = api.post(f"/api/v1/sessions/{sid}/events",
                     json={"type": name, "ts": ts, "payload": payload}, headers=h)
        assert r.status_code == 200, r.text
    final = api.post(f"/api/v1/sessions/{sid}/finalize", headers=h).json()
    assert final["verdict"] == "taken", final
    print("Норма: taken, confidence", final["confidence"])


def check_cheat():
    _, h = make_user()
    dose = api.post("/api/v1/doses", json={"expected_pill_type": "white_round"},
                    headers=h).json()
    sid = api.post(f"/api/v1/doses/{dose['id']}/dispense", headers=h).json()["id"]
    chain = [("pill_in_hand", .4, {}),
             ("pill_type", .5, {"label": "red_capsule"}),
             ("lip_press", .7, {"score": 0.9}),
             ("hand_to_mouth", 1.1, {}),
             ("swallow", 1.9, {}),
             ("pill_gone", 2.2, {})]
    for name, ts, payload in chain:
        r = api.post(f"/api/v1/sessions/{sid}/events",
                     json={"type": name, "ts": ts, "payload": payload}, headers=h)
        assert r.status_code == 200, r.text
    final = api.post(f"/api/v1/sessions/{sid}/finalize", headers=h).json()
    assert final["verdict"] == "suspicious", final
    assert "PILL_TYPE_MISMATCH" in final["reasons"]
    assert "LIP_PRESS" in final["reasons"]
    print("Обман: suspicious, причины", final["reasons"])


def check_frames():
    _, h = make_user()
    dose = api.post("/api/v1/doses", json={}, headers=h).json()
    sid = api.post(f"/api/v1/doses/{dose['id']}/dispense", headers=h).json()["id"]
    frame = np.full((480, 640, 3), 30, np.uint8)
    cv2.circle(frame, (320, 240), 14, (240, 240, 240), -1)
    ok, buffer = cv2.imencode(".jpg", frame)
    assert ok
    image = "data:image/jpeg;base64," + base64.b64encode(buffer).decode()
    r = api.post(f"/api/v1/sessions/{sid}/frames",
                 json={"image_b64": image, "ts": 0.5}, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True, body
    print("Кадр: пайплайн активен, событий", len(body["events"]))


def check_rbac():
    admin, ha = make_user(prefix="admin")
    staff, hs = make_user(prefix="staff")
    patient, hp = make_user(prefix="pat")
    org = api.post("/api/v1/organizations", json={"name": "Клиника"}, headers=ha).json()
    api.post(f"/api/v1/organizations/{org['id']}/members",
             json={"username": staff["username"], "role": "staff"}, headers=ha).raise_for_status()
    api.post(f"/api/v1/organizations/{org['id']}/members",
             json={"username": patient["username"], "role": "patient"}, headers=ha).raise_for_status()
    dose = api.post("/api/v1/doses", json={"patient_id": patient["user_id"]}, headers=hs)
    assert dose.status_code == 201, dose.text
    outsider, ho = make_user(prefix="out")
    assert api.get("/api/v1/doses", headers=ho).json() == []
    assert api.post(f"/api/v1/doses/{dose.json()['id']}/dispense", headers=ho).status_code == 403
    print("RBAC: свой видит, чужой получает 403")


if __name__ == "__main__":
    print("health:", api.get("/api/v1/health").json())
    check_sites()
    check_normal()
    check_cheat()
    check_frames()
    check_rbac()
    print("ВСЁ OK")
