from pathlib import Path
import sqlite3
import sys

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import auth
from main import create_app
from conftest import seeded_user


def test_verify_password_rejects_empty_or_invalid_hash():
    assert auth.verify_password("candidate", "") is False
    assert auth.verify_password("candidate", "not-a-hash") is False
    assert auth.verify_password("candidate", "$argon2id$malformed") is False


def test_login_attempts_keep_only_1000_usernames_and_drop_the_oldest():
    attempts = auth.LoginAttempts(clock=lambda: 0.0)
    for _ in range(4):
        attempts.record_failure("oldest")
    for index in range(999):
        attempts.record_failure(f"user-{index}")

    attempts.record_failure("newest")

    assert len(attempts._attempts) == 1000
    for _ in range(4):
        attempts.record_failure("oldest")
    assert not attempts.is_blocked("oldest")


def test_login_returns_token_accepted_by_protected_routes(tmp_path):
    user = seeded_user()
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        response = client.post(
            "/login",
            json={
                "username": f"  {user['username'].upper()} ",
                "password": user["password"],
            },
        )

        assert response.status_code == 200
        token = response.json()["access_token"]
        subscriptions = client.get(
            "/subscriptions",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert subscriptions.status_code == 200


def test_login_rejects_invalid_credentials(tmp_path):
    user = seeded_user()
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        response = client.post(
            "/login",
            json={"username": user["username"], "password": "incorrect"},
        )

    assert response.status_code == 401
    assert response.json()["error"] == "invalid_credentials"


def test_seeded_password_is_argon2_hashed(tmp_path):
    user = seeded_user()
    database_file = tmp_path / "payall.sqlite"
    with TestClient(create_app(database_file)):
        with sqlite3.connect(database_file) as connection:
            stored_hash = connection.execute(
                'SELECT password_hash FROM "user" WHERE username = ?',
                (user["username"],),
            ).fetchone()[0]

    assert stored_hash.startswith("$argon2")
    assert user["password"] not in stored_hash


def test_unknown_and_wrong_password_use_same_response(tmp_path):
    user = seeded_user()
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        wrong_password = client.post(
            "/login",
            json={"username": user["username"], "password": "incorrect"},
        )
        unknown_username = client.post(
            "/login",
            json={"username": "not-a-user", "password": "incorrect"},
        )

    assert wrong_password.status_code == unknown_username.status_code == 401
    assert wrong_password.json() == unknown_username.json()


def test_unknown_username_still_checks_password_hash(tmp_path, monkeypatch):
    calls = []
    original_verify_password = auth.verify_password

    def tracked_verify_password(password, stored_hash):
        calls.append(stored_hash)
        return original_verify_password(password, stored_hash)

    monkeypatch.setattr(auth, "verify_password", tracked_verify_password)
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        response = client.post(
            "/login",
            json={"username": "not-a-user", "password": "incorrect"},
        )

    assert response.status_code == 401
    assert len(calls) == 1


def test_login_attempt_limit_and_success_reset(tmp_path):
    user = seeded_user()
    clock = [0.0]
    with TestClient(
        create_app(tmp_path / "payall.sqlite", login_clock=lambda: clock[0])
    ) as client:
        for username in ("hoi", " HOI ", "Hoi", "hoi", " hoi"):
            response = client.post(
                "/login",
                json={"username": username, "password": "incorrect"},
            )
            assert response.status_code == 401

        blocked = client.post(
            "/login",
            json={"username": " HOI ", "password": user["password"]},
        )
        other_user = client.post(
            "/login",
            json={"username": user["username"], "password": user["password"]},
        )
        assert blocked.status_code == 429
        assert blocked.json() == {
            "error": "too_many_attempts",
            "field": "username",
            "message": "Too many failed attempts. Please wait one minute and try again.",
        }
        assert blocked.headers["Retry-After"] == "60"
        retry_header = (
            client.get("/openapi.json")
            .json()["paths"]["/login"]["post"]["responses"]["429"]["headers"]["Retry-After"]
        )
        assert retry_header["schema"]["type"] == "integer"
        assert other_user.status_code == 200

        clock[0] += 61
        recovered = client.post(
            "/login",
            json={"username": "hoi", "password": user["password"]},
        )
        assert recovered.status_code == 200

        for _ in range(4):
            response = client.post(
                "/login",
                json={"username": "hoi", "password": "incorrect"},
            )
            assert response.status_code == 401

        reset = client.post(
            "/login",
            json={"username": "hoi", "password": user["password"]},
        )
        assert reset.status_code == 200

        for _ in range(4):
            response = client.post(
                "/login",
                json={"username": "hoi", "password": "incorrect"},
            )
            assert response.status_code == 401


def test_protected_route_rejects_missing_token(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        response = client.get("/subscriptions")

    assert response.status_code == 401


def test_logout_revokes_token(tmp_path):
    user = seeded_user()
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        login = client.post(
            "/login",
            json={"username": user["username"], "password": user["password"]},
        )
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        logout = client.post("/logout", headers=headers)
        subscriptions = client.get("/subscriptions", headers=headers)

    assert logout.status_code == 204
    assert subscriptions.status_code == 401


def test_login_migrates_existing_user_table(tmp_path):
    database_file = tmp_path / "payall.sqlite"
    user = seeded_user()
    with sqlite3.connect(database_file) as connection:
        connection.execute(
            'CREATE TABLE "user" ('
            "id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE, "
            "currency TEXT NOT NULL, reminder_days INTEGER NOT NULL, created_at DATETIME NOT NULL)"
        )
        connection.execute(
            'INSERT INTO "user" (id, name, email, currency, reminder_days, created_at) '
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                user["id"],
                user["name"],
                user["email"],
                user["currency"],
                user["reminder_days"],
                user["created_at"],
            ),
        )

    with TestClient(create_app(database_file)) as client:
        response = client.post(
            "/login",
            json={"username": user["username"], "password": user["password"]},
        )

    assert response.status_code == 200
