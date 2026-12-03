"""Web Push: подписка, отписка, статус и выключенный режим."""

from backend.app.config import get_settings

ENDPOINT = "https://fcm.googleapis.com/fcm/send/AAAA-test-endpoint-0001"


def _keys():
    return {"p256dh": "B" * 87 + "=", "auth": "a" * 22 + "="}


def test_vapid_public_key_exposed(client):
    body = client.get("/api/v1/push/vapid-public-key").json()
    assert body["enabled"] is True
    assert len(body["key"]) > 40  # ключ из .env


def test_subscribe_then_status_and_unsubscribe(client, make_user):
    user = make_user("patient", "push-1")
    headers = user["headers"]

    sub = client.post(
        "/api/v1/push/subscribe",
        json={"endpoint": ENDPOINT, "keys": _keys()},
        headers=headers,
    )
    assert sub.status_code == 200, sub.text
    assert sub.json()["subscriptions"] == 1

    status = client.get("/api/v1/push/status", headers=headers).json()
    assert status["enabled"] is True
    assert status["subscriptions"] == 1

    # повторная подписка того же endpoint не создаёт дублей
    again = client.post(
        "/api/v1/push/subscribe",
        json={"endpoint": ENDPOINT, "keys": _keys()},
        headers=headers,
    )
    assert again.json()["subscriptions"] == 1

    off = client.post("/api/v1/push/unsubscribe", headers=headers)
    assert off.status_code == 200
    assert off.json()["subscriptions"] == 0


def test_subscribe_requires_auth(client):
    response = client.post(
        "/api/v1/push/subscribe",
        json={"endpoint": ENDPOINT, "keys": _keys()},
    )
    assert response.status_code in (401, 403)


def test_subscribe_rejected_when_push_disabled(client, make_user):
    settings = get_settings()
    previous = settings.push_lead_minutes
    settings.push_lead_minutes = 0  # выключено
    try:
        user = make_user("patient", "push-2")
        response = client.post(
            "/api/v1/push/subscribe",
            json={"endpoint": ENDPOINT + "-off", "keys": _keys()},
            headers=user["headers"],
        )
        assert response.status_code == 503
    finally:
        settings.push_lead_minutes = previous


def test_subscribe_rejects_malformed_payload(client, make_user):
    user = make_user("patient", "push-3")
    bad = client.post(
        "/api/v1/push/subscribe",
        json={"endpoint": "short", "keys": {"p256dh": "", "auth": ""}},
        headers=user["headers"],
    )
    assert bad.status_code == 422


def test_deleting_account_removes_push_subscriptions(client, make_user):
    guardian, pid = None, None
    guardian = make_user("guardian", "push-del")
    invite = client.post(
        "/api/v1/patients/invite",
        json={"first_name": "Пуш", "last_name": "Тест", "email": None},
        headers=guardian["headers"],
    )
    pid = invite.json()["patient_id"]

    # подписка на аккаунте пациента — уходим через эндпоинт пациента
    from backend.app.db import PushSubscription, SessionLocal

    db = SessionLocal()
    try:
        db.add(
            PushSubscription(
                user_id=pid,
                endpoint="https://fcm.example/delete-me",
                p256dh="B" * 20,
                auth="a" * 10,
            )
        )
        db.commit()
        assert (
            db.query(PushSubscription).filter(PushSubscription.user_id == pid).count()
            == 1
        )
    finally:
        db.close()

    assert client.delete(
        f"/api/v1/patients/{pid}", headers=guardian["headers"]
    ).status_code == 200

    db = SessionLocal()
    try:
        assert (
            db.query(PushSubscription).filter(PushSubscription.user_id == pid).count()
            == 0
        ), "подписки должны удалиться вместе с аккаунтом"
    finally:
        db.close()
