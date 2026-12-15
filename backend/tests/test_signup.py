from pathlib import Path
import sqlite3
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from main import create_app


def signup_payload(**overrides):
    return {
        "name": "New User",
        "email": "new.user@example.com",
        "username": "newuser",
        "password": "a secure password",
        **overrides,
    }


def test_signup_can_sign_in_and_returns_only_public_user_data(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        signup = client.post("/signup", json=signup_payload(name=" New User "))
        assert signup.status_code == 201
        user = signup.json()
        assert set(user) == {"id", "name", "username"}
        assert user["name"] == "New User"
        assert user["username"] == "newuser"
        assert not {"password", "password_hash", "access_token"} & user.keys()

        login = client.post(
            "/login",
            json={"username": "newuser", "password": "a secure password"},
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        me = client.get("/me", headers=headers)
        subscriptions = client.get("/subscriptions", headers=headers)

    assert me.status_code == 200
    assert me.json() == {**user, "active_sessions": 1}
    assert subscriptions.status_code == 200
    assert subscriptions.json()["subscriptions"] == []


@pytest.mark.parametrize("name", ["", "   ", "n" * 61])
def test_signup_rejects_invalid_name(tmp_path, name):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        response = client.post("/signup", json=signup_payload(name=name))

    assert response.status_code == 422
    assert response.json()["error"] == "invalid_name"
    assert response.json()["field"] == "name"


@pytest.mark.parametrize("email", ["not-an-email", "user@example", "e" * 250 + "@x.co"])
def test_signup_rejects_invalid_email(tmp_path, email):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        response = client.post("/signup", json=signup_payload(email=email))

    assert response.status_code == 422
    assert response.json()["error"] == "invalid_email"
    assert response.json()["field"] == "email"


def test_signup_stores_a_hashed_password(tmp_path):
    database_file = tmp_path / "payall.sqlite"
    with TestClient(create_app(database_file)) as client:
        assert client.post("/signup", json=signup_payload()).status_code == 201

    with sqlite3.connect(database_file) as connection:
        stored_hash = connection.execute(
            'SELECT password_hash FROM "user" WHERE username = ?',
            ("newuser",),
        ).fetchone()[0]

    assert stored_hash.startswith("$argon2")
    assert stored_hash != "a secure password"


def test_signup_normalizes_username_and_rejects_duplicate(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        created = client.post(
            "/signup",
            json=signup_payload(username="  NewUser1 "),
        )
        duplicate = client.post(
            "/signup",
            json=signup_payload(username="newuser1"),
        )

    assert created.status_code == 201
    assert created.json()["username"] == "newuser1"
    assert duplicate.status_code == 409
    assert duplicate.json()["error"] == "username_taken"
    assert duplicate.json()["field"] == "username"


def test_signup_rejects_duplicate_email_case_insensitively(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        created = client.post("/signup", json=signup_payload())
        duplicate = client.post(
            "/signup",
            json=signup_payload(
                email="  NEW.USER@EXAMPLE.COM ",
                username="anotheruser",
            ),
        )

    assert created.status_code == 201
    assert duplicate.status_code == 409
    assert duplicate.json()["error"] == "email_taken"
    assert duplicate.json()["field"] == "email"


def test_signup_enforces_password_length_and_allows_spaces(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        too_short = client.post(
            "/signup",
            json=signup_payload(password="fourteen chars"),
        )
        valid = client.post(
            "/signup",
            json=signup_payload(password="long password !"),
        )

    assert too_short.status_code == 422
    assert too_short.json()["field"] == "password"
    assert too_short.json()["error"] == "invalid_password"
    assert valid.status_code == 201


@pytest.mark.parametrize("username", ["ab", "-abc", "has space"])
def test_signup_rejects_invalid_username(tmp_path, username):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        response = client.post(
            "/signup",
            json=signup_payload(username=username),
        )

    assert response.status_code == 422
    assert response.json()["error"] == "invalid_username"
    assert response.json()["field"] == "username"


def test_signup_forbids_unknown_role_field(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        response = client.post(
            "/signup",
            json=signup_payload(role="admin"),
        )

    assert response.status_code == 422


def test_me_requires_a_valid_token(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        response = client.get("/me")

    assert response.status_code == 401
    assert response.json()["error"] == "authentication_required"


def test_new_user_cannot_read_mohameds_subscription(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        client.post("/signup", json=signup_payload())
        login = client.post(
            "/login",
            json={"username": "newuser", "password": "a secure password"},
        )
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        response = client.get("/subscriptions/1", headers=headers)

    assert response.status_code == 404
