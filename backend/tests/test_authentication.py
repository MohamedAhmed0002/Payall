from pathlib import Path
import sqlite3
import sys

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from main import create_app
from conftest import seeded_user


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
