"""401 means no valid login; 404 means an object does not exist for this user.
We intentionally return 404 instead of 403 so users cannot learn which
subscription IDs exist.
"""

from contextlib import contextmanager
from datetime import date

import pytest
from fastapi.testclient import TestClient

from conftest import login_as
from main import create_app


@contextmanager
def client_for(tmp_path):
    app = create_app(
        tmp_path / "payall.sqlite",
        today=lambda: date(2026, 11, 5),
    )
    with TestClient(app) as client:
        yield client


def assert_authentication_required(response):
    assert response.status_code == 401
    body = response.json()
    assert body["error"] == "authentication_required"
    assert body["field"] == "authorization"
    assert body["message"]
    assert response.headers["www-authenticate"] == "Bearer"


def test_mohamed_can_list_owned_subscriptions(tmp_path):
    with client_for(tmp_path) as client:
        response = client.get(
            "/subscriptions",
            headers=login_as(client, "mohamed"),
        )

    assert response.status_code == 200
    assert {item["id"] for item in response.json()["subscriptions"]} == {1, 2, 3}


def test_mohamed_can_delete_owned_subscription(tmp_path):
    with client_for(tmp_path) as client:
        headers = login_as(client, "mohamed")
        response = client.delete("/subscriptions/1", headers=headers)

    assert response.status_code == 204


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/subscriptions", None),
        ("GET", "/catalog", None),
        ("DELETE", "/subscriptions/1", None),
        (
            "POST",
            "/subscriptions",
            {"catalog_id": 1, "start_date": "2026-01-15", "auto_pay": False},
        ),
    ],
)
def test_routes_require_login(tmp_path, method, path, body):
    with client_for(tmp_path) as client:
        response = client.request(method, path, json=body)

    assert_authentication_required(response)


def test_invalid_token_requires_login(tmp_path):
    with client_for(tmp_path) as client:
        response = client.get(
            "/subscriptions",
            headers={"Authorization": "Bearer not-a-real-token"},
        )

    assert_authentication_required(response)


def test_hoi_cannot_access_or_change_mohameds_subscription(tmp_path):
    with client_for(tmp_path) as client:
        mohamed_headers = login_as(client, "mohamed")
        before = client.get("/subscriptions/1", headers=mohamed_headers)
        assert before.status_code == 200
        original = {
            field: before.json()[field]
            for field in ("price", "status", "payment_status")
        }

        hoi_headers = login_as(client, "hoi")
        attempts = [
            client.get("/subscriptions/1", headers=hoi_headers),
            client.patch(
                "/subscriptions/1",
                json={"price": 1},
                headers=hoi_headers,
            ),
            client.post("/subscriptions/1/payments", headers=hoi_headers),
            client.post("/subscriptions/1/cancel", headers=hoi_headers),
            client.post("/notifications/1/dismiss", headers=hoi_headers),
            client.delete("/subscriptions/1", headers=hoi_headers),
        ]
        for response in attempts:
            assert response.status_code == 404
            assert response.json()["error"] == "subscription_not_found"

        after = client.get("/subscriptions/1", headers=mohamed_headers)

    assert after.status_code == 200
    assert {field: after.json()[field] for field in original} == original


def test_hoi_sees_only_own_subscription_and_history(tmp_path):
    with client_for(tmp_path) as client:
        headers = login_as(client, "hoi")
        subscriptions = client.get("/subscriptions", headers=headers)
        history = client.get("/history", headers=headers)

    assert subscriptions.status_code == 200
    assert subscriptions.json()["subscriptions"] == []
    assert history.status_code == 200
    assert history.json()["items"] == []


def test_settings_are_separate_per_user(tmp_path):
    with client_for(tmp_path) as client:
        hoi_headers = login_as(client, "hoi")
        update = client.patch(
            "/settings",
            json={"reminder_days": 3},
            headers=hoi_headers,
        )
        mohamed_headers = login_as(client, "mohamed")
        settings = client.get("/settings", headers=mohamed_headers)

    assert update.status_code == 200
    assert update.json()["reminder_days"] == 3
    assert settings.status_code == 200
    assert settings.json()["reminder_days"] == 7


def test_mohamed_cannot_access_hois_new_subscription(tmp_path):
    with client_for(tmp_path) as client:
        hoi_headers = login_as(client, "hoi")
        created = client.post(
            "/subscriptions",
            json={"catalog_id": 1, "start_date": "2026-01-15", "auto_pay": False},
            headers=hoi_headers,
        )
        assert created.status_code == 201
        subscription_id = created.json()["id"]

        mohamed_headers = login_as(client, "mohamed")
        read = client.get(f"/subscriptions/{subscription_id}", headers=mohamed_headers)
        delete = client.delete(
            f"/subscriptions/{subscription_id}",
            headers=mohamed_headers,
        )
        still_owned = client.get(
            f"/subscriptions/{subscription_id}",
            headers=hoi_headers,
        )

    for response in (read, delete):
        assert response.status_code == 404
        assert response.json()["error"] == "subscription_not_found"
    assert still_owned.status_code == 200
