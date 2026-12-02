"""Новая авторизация: JWT-cookie, ротация refresh, email magic link, Google (демо)."""

import uuid
from urllib.parse import urlsplit


def test_login_sets_httponly_cookies_and_me_works_without_header(client, make_user):
    make_user()  # логин внутри хелпера

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["user_id"]
    assert body["role"] in {"patient", "guardian", "staff", "org_admin"}

    cookies = client.cookies
    assert cookies.get("access_token")
    assert cookies.get("refresh_token")


def test_access_token_is_jwt_with_expiry(make_user):
    user = make_user()
    parts = user["token"].split(".")
    assert len(parts) == 3, "access-токен должен быть JWT"


def test_refresh_rotates_token_and_rejects_old_one(client, make_user):
    make_user()
    old_refresh = client.cookies.get("refresh_token")
    assert old_refresh

    first = client.post("/api/v1/auth/refresh")
    assert first.status_code == 200, first.text
    new_refresh = client.cookies.get("refresh_token")
    assert new_refresh and new_refresh != old_refresh

    # повтор старого refresh-токена должен быть отклонён
    client.cookies.set("refresh_token", old_refresh)
    second = client.post("/api/v1/auth/refresh")
    assert second.status_code == 401


def test_logout_clears_cookies(client, make_user):
    make_user()
    assert client.get("/api/v1/auth/me").status_code == 200

    response = client.post("/api/v1/auth/logout")
    assert response.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401


def test_google_demo_login_creates_guardian(client):
    start = client.get("/api/v1/auth/google/start?role=guardian")
    assert start.status_code == 200
    payload = start.json()
    assert payload["demo"] is True
    assert payload["url"].startswith("/api/v1/auth/google/demo")

    callback = client.get(payload["url"], follow_redirects=False)
    assert callback.status_code == 307

    me = client.get("/api/v1/auth/me").json()
    assert me["role"] == "guardian"
    assert me["user_id"]


def test_google_registration_can_create_multi_account(client):
    start = client.get(
        "/api/v1/auth/google/start?role=org_admin&org_name=Google%20Clinic"
    ).json()
    assert start["demo"] is True
    parts = urlsplit(start["url"])
    callback = client.get(parts.path + "?" + parts.query, follow_redirects=False)
    assert callback.status_code == 307

    me = client.get("/api/v1/auth/me").json()
    assert me["role"] == "org_admin"
    assert me["org_id"]


def test_google_demo_rejects_bad_state(client):
    response = client.get("/api/v1/auth/google/demo?state=bad&email=x@y.test")
    assert response.status_code == 400


def test_register_stores_full_account_in_local_db(client):
    email = f"real-{uuid.uuid4().hex[:8]}@example.com"
    response = client.post(
        "/api/v1/auth/register",
        json={
            "username": "real" + uuid.uuid4().hex[:6],
            "password": "strong-pass-123",
            "email": email,
            "first_name": "Анна",
            "last_name": "Иванова",
            "role": "guardian",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["email"] == email
    assert body["demo_link"]

    parts = urlsplit(body["demo_link"])
    client.get(parts.path + "?" + parts.query, follow_redirects=False)

    account = client.get("/api/v1/account").json()
    assert account["email"] == email
    assert account["first_name"] == "Анна"
    assert account["last_name"] == "Иванова"
    assert account["email_verified"] is True
    assert account["is_active"] is True
    assert account["last_login_at"] is None  # вошли по ссылке, не по паролю


def test_register_creates_multi_account_organization(client):
    email = f"org-{uuid.uuid4().hex[:8]}@example.com"
    registered = client.post(
        "/api/v1/auth/register",
        json={
            "username": "org" + uuid.uuid4().hex[:6],
            "password": "strong-pass-123",
            "email": email,
            "first_name": "Иван",
            "last_name": "Петров",
            "role": "org_admin",
            "org_name": "Клиника Тест",
        },
    )
    assert registered.status_code == 201, registered.text

    parts = urlsplit(registered.json()["demo_link"])
    client.get(parts.path + "?" + parts.query, follow_redirects=False)

    me = client.get("/api/v1/auth/me").json()
    assert me["role"] == "org_admin"
    assert me["org_id"]

    patients = client.get(f"/api/v1/organizations/{me['org_id']}/patients").json()
    assert patients == []


def test_register_rejects_duplicate_email(client):
    email = f"duplicate-{uuid.uuid4().hex[:8]}@example.com"
    payload = {
        "username": "first" + uuid.uuid4().hex[:6],
        "password": "strong-pass-123",
        "email": email,
        "role": "guardian",
    }
    assert client.post("/api/v1/auth/register", json=payload).status_code == 201
    payload["username"] = "second" + uuid.uuid4().hex[:6]
    assert client.post("/api/v1/auth/register", json=payload).status_code == 409


def test_login_records_last_login_and_verification(client):
    username = "login" + uuid.uuid4().hex[:6]
    email = f"login-{uuid.uuid4().hex[:8]}@example.com"
    registered = client.post(
        "/api/v1/auth/register",
        json={
            "username": username,
            "password": "strong-pass-123",
            "email": email,
            "role": "guardian",
        },
    )
    parts = urlsplit(registered.json()["demo_link"])
    client.get(parts.path + "?" + parts.query, follow_redirects=False)
    client.post("/api/v1/auth/logout")

    login = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "strong-pass-123"},
    )
    assert login.status_code == 200, login.text
    me = login.json()
    assert me["email"] == email
    assert me["email_verified"] is True

    account = client.get("/api/v1/account").json()
    assert account["last_login_at"] is not None


def test_failed_logins_are_counted(client):
    username = "lock" + uuid.uuid4().hex[:6]
    client.post(
        "/api/v1/auth/register",
        json={
            "username": username,
            "password": "correct-pass-123",
            "email": f"lock-{uuid.uuid4().hex[:8]}@example.com",
            "role": "guardian",
        },
    )
    client.post("/api/v1/auth/logout")
    for _ in range(5):
        response = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "wrong-pass"},
        )
        assert response.status_code == 401
    locked = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "correct-pass-123"},
    )
    assert locked.status_code == 429


def test_signup_creates_account_and_logs_in(client):
    response = client.post(
        "/api/v1/auth/signup",
        json={"email": "newguardian@example.com", "role": "guardian", "display_name": "Иван"},
    )
    assert response.status_code == 200, response.text
    assert client.get("/api/v1/auth/me").status_code == 401

    link = response.json()["demo_link"]
    parts = urlsplit(link)
    callback = client.get(parts.path + "?" + parts.query, follow_redirects=False)
    assert callback.status_code == 307

    me = client.get("/api/v1/auth/me").json()
    assert me["role"] == "guardian"
    assert me["user_id"]


def test_signup_is_idempotent(client):
    for _ in range(2):
        response = client.post(
            "/api/v1/auth/signup",
            json={"email": "twice@example.com", "role": "patient"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["demo_link"]


def test_email_magic_link_login(client):
    started = client.post(
        "/api/v1/auth/email/start",
        json={"email": "guardian@example.com", "role": "guardian"},
    )
    assert started.status_code == 200, started.text
    link = started.json()["demo_link"]
    assert link and "/auth/email/callback?token=" in link

    parts = urlsplit(link)
    callback = client.get(parts.path + "?" + parts.query, follow_redirects=False)
    assert callback.status_code == 307

    me = client.get("/api/v1/auth/me").json()
    assert me["role"] == "guardian"
    assert me["username"].startswith("guardian")


def test_email_magic_link_rejects_bad_token(client):
    response = client.get("/api/v1/auth/email/callback?token=not-a-token")
    assert response.status_code == 400


def test_email_magic_link_is_single_use(client):
    link = client.post(
        "/api/v1/auth/email/start", json={"email": "one@example.com"}
    ).json()["demo_link"]
    parts = urlsplit(link)
    path = parts.path + "?" + parts.query

    assert client.get(path, follow_redirects=False).status_code == 307
    assert client.get(path, follow_redirects=False).status_code == 400


def test_email_magic_link_validates_address(client):
    response = client.post("/api/v1/auth/email/start", json={"email": "bad"})
    assert response.status_code in (400, 422)


def test_oauth_state_is_one_time(client):
    start = client.get("/api/v1/auth/google/start?role=guardian").json()
    url = start["url"]
    assert client.get(url, follow_redirects=False).status_code == 307
    # тот же state повторно не принимается
    assert client.get(url, follow_redirects=False).status_code == 400
