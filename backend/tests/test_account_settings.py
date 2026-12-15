from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient
from sqlmodel import Session, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from main import create_app
from models import (
    AuthToken,
    Category,
    ExchangeRate,
    Payment,
    Subscription,
    User,
    UserSubscription,
)


SEED = json.loads(
    (Path(__file__).resolve().parents[1] / "seed.json").read_text(encoding="utf-8")
)


def login_headers(client, username):
    user = next(
        account
        for account in [SEED["user"], *SEED["team_accounts"]]
        if account["username"] == username
    )
    response = client.post(
        "/login",
        json={"username": username, "password": user["password"]},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def shared_data_snapshot(session):
    return {
        "categories": [
            (row.id, row.name) for row in session.exec(select(Category)).all()
        ],
        "catalog": [
            (row.id, row.name, row.category_id, row.default_price_rappen, row.billing_period)
            for row in session.exec(select(Subscription)).all()
        ],
        "exchange_rates": [
            (
                row.id,
                row.currency,
                row.rate_date,
                row.chf_per_unit_millionths,
                row.fetched_at.replace(tzinfo=None),
            )
            for row in session.exec(select(ExchangeRate)).all()
        ],
    }


def test_me_reports_active_sessions_after_two_logins(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        first_headers = login_headers(client, "mohamed")
        login_headers(client, "mohamed")

        response = client.get("/me", headers=first_headers)

    assert response.status_code == 200
    assert response.json()["active_sessions"] == 2
    assert response.json()["username"] == "mohamed"


def test_change_password_validates_and_revokes_other_tokens(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        token_a = login_headers(client, "mohamed")
        token_b = login_headers(client, "mohamed")

        wrong_password = client.post(
            "/me/password",
            headers=token_a,
            json={
                "current_password": "not the current password",
                "new_password": "a new secure password",
            },
        )
        short_password = client.post(
            "/me/password",
            headers=token_a,
            json={
                "current_password": "PayallDemo!2026",
                "new_password": "12345678901234",
            },
        )
        changed = client.post(
            "/me/password",
            headers=token_a,
            json={
                "current_password": "PayallDemo!2026",
                "new_password": "a new secure password",
            },
        )
        current_token = client.get("/me", headers=token_a)
        other_token = client.get("/me", headers=token_b)
        old_password_login = client.post(
            "/login",
            json={"username": "mohamed", "password": "PayallDemo!2026"},
        )
        new_password_login = client.post(
            "/login",
            json={"username": "mohamed", "password": "a new secure password"},
        )

    assert wrong_password.status_code == 403
    assert wrong_password.json()["error"] == "wrong_password"
    assert wrong_password.json()["field"] == "current_password"
    assert short_password.status_code == 422
    assert short_password.json()["error"] == "invalid_password"
    assert short_password.json()["field"] == "new_password"
    assert changed.status_code == 204
    assert current_token.status_code == 200
    assert other_token.status_code == 401
    assert old_password_login.status_code == 401
    assert new_password_login.status_code == 200


def test_logout_others_preserves_current_and_other_users_sessions(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        token_a = login_headers(client, "hoi")
        token_b = login_headers(client, "hoi")
        mohamed_token = login_headers(client, "mohamed")

        response = client.post("/me/logout-others", headers=token_a)
        current_token = client.get("/me", headers=token_a)
        other_token = client.get("/me", headers=token_b)
        other_user_token = client.get("/me", headers=mohamed_token)

    assert response.status_code == 200
    assert response.json() == {"active_sessions": 1}
    assert current_token.status_code == 200
    assert other_token.status_code == 401
    assert other_user_token.status_code == 200


def test_delete_account_removes_only_account_data_and_allows_signup_again(tmp_path):
    database_file = tmp_path / "payall.sqlite"
    with TestClient(create_app(database_file)) as client:
        mohamed_token = login_headers(client, "mohamed")
        login_headers(client, "mohamed")
        hoi_token = login_headers(client, "hoi")
        hoi_subscription = client.post(
            "/subscriptions",
            headers=hoi_token,
            json={"catalog_id": 1, "start_date": "2026-01-15", "auto_pay": False},
        )
        assert hoi_subscription.status_code == 201

        with Session(client.app.state.engine) as session:
            session.add(
                Payment(
                    subscription_id=1,
                    period_start=date(2026, 12, 1),
                    amount_rappen=1890,
                    currency="CHF",
                    amount_chf_rappen=1890,
                    chf_per_unit_millionths=1_000_000,
                    rate_date=date(2026, 12, 1),
                    paid_on=date(2026, 12, 1),
                    method="manual",
                )
            )
            session.add(
                ExchangeRate(
                    currency="USD",
                    rate_date=date(2026, 12, 1),
                    chf_per_unit_millionths=900_000,
                    fetched_at=datetime.now(timezone.utc),
                )
            )
            session.commit()
            shared_data_before = shared_data_snapshot(session)

        wrong_password = client.request(
            "DELETE", "/me", headers=mohamed_token, json={"password": "incorrect"}
        )
        with Session(client.app.state.engine) as session:
            assert session.exec(
                select(User).where(User.username == "mohamed")
            ).first() is not None
            assert len(
                session.exec(select(AuthToken).where(AuthToken.user_id == 1)).all()
            ) == 2
            assert len(
                session.exec(
                    select(UserSubscription).where(UserSubscription.user_id == 1)
                ).all()
            ) == 3
            assert len(session.exec(select(Payment)).all()) == 1

        deleted = client.request(
            "DELETE",
            "/me",
            headers=mohamed_token,
            json={"password": "PayallDemo!2026"},
        )
        with Session(client.app.state.engine) as session:
            assert session.exec(
                select(User).where(User.username == "mohamed")
            ).first() is None
            assert len(
                session.exec(
                    select(UserSubscription).where(UserSubscription.user_id == 1)
                ).all()
            ) == 0
            assert len(session.exec(select(Payment)).all()) == 0
            assert len(
                session.exec(select(AuthToken).where(AuthToken.user_id == 1)).all()
            ) == 0
            assert shared_data_snapshot(session) == shared_data_before
            assert len(
                session.exec(
                    select(UserSubscription).where(UserSubscription.user_id == 4)
                ).all()
            ) == 1

        old_token = client.get("/me", headers=mohamed_token)
        old_login = client.post(
            "/login",
            json={"username": "mohamed", "password": "PayallDemo!2026"},
        )
        recreated = client.post(
            "/signup",
            json={
                "name": "Mohamed",
                "email": "mohamed@payall.local",
                "username": "mohamed",
                "password": "a replacement account password",
            },
        )
        hoi_login = client.get("/me", headers=hoi_token)
        hoi_subscriptions = client.get("/subscriptions", headers=hoi_token)

        with Session(client.app.state.engine) as session:
            assert session.exec(
                select(User).where(User.username == "mohamed")
            ).first() is not None

    assert wrong_password.status_code == 403
    assert wrong_password.json()["error"] == "wrong_password"
    assert wrong_password.json()["field"] == "password"
    assert deleted.status_code == 204
    assert old_token.status_code == 401
    assert old_login.status_code == 401
    assert recreated.status_code == 201
    assert hoi_login.status_code == 200
    assert hoi_subscriptions.status_code == 200
    assert len(hoi_subscriptions.json()["subscriptions"]) == 1


def test_account_security_routes_require_authentication(tmp_path):
    with TestClient(create_app(tmp_path / "payall.sqlite")) as client:
        password_change = client.post(
            "/me/password",
            json={
                "current_password": "PayallDemo!2026",
                "new_password": "a new secure password",
            },
        )
        logout_others = client.post("/me/logout-others")
        delete_account = client.request("DELETE", "/me", json={"password": "secret"})

    for response in (password_change, logout_others, delete_account):
        assert response.status_code == 401
        assert response.json()["error"] == "authentication_required"
