import os
import time
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Callable, Literal

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlmodel import Session

from database import initialise, make_engine
from models import (
    Category,
    CatalogItem,
    AuthenticatedUser,
    Error,
    LoginInput,
    LoginOutput,
    MeOutput,
    CurrentUserOutput,
    PasswordChangeInput,
    PasswordInput,
    SignupInput,
    SubscriptionInput,
    SubscriptionList,
    SubscriptionOutput,
    SubscriptionUpdate,
    PaymentOutput,
    HistoryOutput,
    NotificationOutput,
    SettingsOutput,
    SettingsUpdate,
    User,
)
from auth import (
    AuthenticationError,
    LoginAttempts,
    active_session_count,
    change_password,
    delete_account,
    login,
    logout,
    logout_other_sessions,
    register,
    user_from_authorization,
)
from service import (
    create_subscription,
    delete_subscription,
    edit_subscription,
    list_subscriptions,
    list_categories,
    list_catalog,
    mark_subscription_paid,
    cancel_subscription,
    dismiss_notification,
    read_subscription,
    list_notifications,
    list_history,
    read_settings,
    update_settings,
)
from errors import PAYALL_ERROR_MESSAGES, PayallError
from rates import RateFetcher, fetch_rate


def create_app(
    database_file: Path,
    *,
    echo: bool = False,
    today=date.today,
    rate_fetcher: RateFetcher | None = None,
    login_clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    engine = make_engine(database_file, echo=echo)

    @asynccontextmanager
    async def lifespan(_app):
        initialise(engine)
        yield
        engine.dispose()

    app = FastAPI(
        title="Payall API",
        version="0.1.0",
        description="API for tracking subscriptions and upcoming charges.",
        lifespan=lifespan,
    )
    app.state.engine = engine
    app.state.login_attempts = LoginAttempts(clock=login_clock)

    def get_session():
        with Session(engine) as session:
            session.info["rate_fetcher"] = rate_fetcher or fetch_rate
            yield session

    DatabaseSession = Annotated[Session, Depends(get_session)]

    def get_current_user(
        session: DatabaseSession,
        authorization: Annotated[str | None, Header()] = None,
    ) -> User:
        return user_from_authorization(session, authorization)

    CurrentUser = Annotated[User, Depends(get_current_user)]

    @app.post(
        "/signup",
        response_model=MeOutput,
        status_code=201,
        tags=["Authentication"],
        operation_id="signup",
        summary="Create an account",
        responses={
            409: {"model": Error, "description": "Username or email is already used"},
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def post_signup(payload: SignupInput, session: DatabaseSession):
        return register(session, payload)

    @app.get(
        "/me",
        response_model=CurrentUserOutput,
        tags=["Authentication"],
        operation_id="getCurrentUser",
        summary="Get the current user",
        responses={
            401: {"model": Error, "description": "Authentication required"},
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def get_me(session: DatabaseSession, current_user: CurrentUser):
        return {
            "id": current_user.id,
            "name": current_user.name,
            "username": current_user.username,
            "active_sessions": active_session_count(session, current_user.id),
        }

    @app.post(
        "/me/password",
        status_code=204,
        tags=["Authentication"],
        operation_id="changePassword",
        summary="Change the current user's password",
        responses={
            401: {"model": Error, "description": "Authentication required"},
            403: {"model": Error, "description": "Current password is incorrect"},
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def post_change_password(
        payload: PasswordChangeInput,
        session: DatabaseSession,
        current_user: CurrentUser,
        authorization: Annotated[str | None, Header()] = None,
    ):
        change_password(
            session,
            current_user,
            authorization,
            payload.current_password,
            payload.new_password,
        )

    @app.post(
        "/me/logout-others",
        tags=["Authentication"],
        operation_id="logoutOtherSessions",
        summary="Sign out all other sessions",
        responses={
            401: {"model": Error, "description": "Authentication required"},
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def post_logout_other_sessions(
        session: DatabaseSession,
        current_user: CurrentUser,
        authorization: Annotated[str | None, Header()] = None,
    ):
        logout_other_sessions(session, current_user.id, authorization)
        return {"active_sessions": active_session_count(session, current_user.id)}

    @app.delete(
        "/me",
        status_code=204,
        tags=["Authentication"],
        operation_id="deleteAccount",
        summary="Permanently delete the current user's account",
        responses={
            401: {"model": Error, "description": "Authentication required"},
            403: {"model": Error, "description": "Password is incorrect"},
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def delete_current_account(
        payload: PasswordInput,
        session: DatabaseSession,
        current_user: CurrentUser,
    ):
        delete_account(session, current_user, payload.password)

    @app.exception_handler(PayallError)
    async def payall_error_handler(_request: Request, error: PayallError):
        return JSONResponse(
            status_code=error.status,
            content={
                "error": error.code,
                "field": error.field,
                "message": PAYALL_ERROR_MESSAGES[error.code],
            },
        )

    @app.exception_handler(AuthenticationError)
    async def authentication_error_handler(_request: Request, _error: AuthenticationError):
        return JSONResponse(
            status_code=401,
            content={
                "error": "authentication_required",
                "field": "authorization",
                "message": PAYALL_ERROR_MESSAGES["authentication_required"],
            },
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_request: Request, error: RequestValidationError):
        detail = error.errors()[0]
        location = detail.get("loc", ())
        field = next((part for part in reversed(location) if isinstance(part, str)), "body")
        return JSONResponse(
            status_code=422,
            content={
                "error": "invalid_input",
                "field": field,
                "message": detail.get("msg", "Invalid input"),
            },
        )

    @app.post(
        "/login",
        response_model=LoginOutput,
        tags=["Authentication"],
        operation_id="login",
        summary="Log in with a username and password",
        responses={
            401: {"model": Error, "description": "Invalid credentials"},
            429: {
                "model": Error,
                "description": "Too many failed login attempts",
                "headers": {
                    "Retry-After": {
                        "description": "Seconds to wait before trying again",
                        "schema": {"type": "integer"},
                    }
                },
            },
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def post_login(payload: LoginInput, session: DatabaseSession):
        if app.state.login_attempts.is_blocked(payload.username):
            return JSONResponse(
                status_code=429,
                content={
                    "error": "too_many_attempts",
                    "field": "username",
                    "message": PAYALL_ERROR_MESSAGES["too_many_attempts"],
                },
                headers={"Retry-After": "60"},
            )
        try:
            access_token, user, expires_in = login(session, payload.username, payload.password)
        except AuthenticationError:
            app.state.login_attempts.record_failure(payload.username)
            return JSONResponse(
                status_code=401,
                content={
                    "error": "invalid_credentials",
                    "field": "username",
                    "message": PAYALL_ERROR_MESSAGES["invalid_credentials"],
                },
                headers={"WWW-Authenticate": "Bearer"},
            )
        app.state.login_attempts.clear(payload.username)
        return LoginOutput(
            access_token=access_token,
            expires_in=expires_in,
            user=AuthenticatedUser(
                id=user.id,
                name=user.name,
                username=user.username,
                role=user.role,
            ),
        )

    @app.post(
        "/logout",
        status_code=204,
        tags=["Authentication"],
        operation_id="logout",
        summary="Log out and revoke the current bearer token",
        responses={
            401: {"model": Error, "description": "Authentication required"},
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def post_logout(
        session: DatabaseSession,
        _current_user: CurrentUser,
        authorization: Annotated[str | None, Header()] = None,
    ):
        logout(session, authorization)

    @app.get(
        "/subscriptions",
        response_model=SubscriptionList,
        tags=["Subscriptions"],
        operation_id="listSubscriptions",
        summary="List subscriptions",
        responses={422: {"model": Error, "description": "Invalid input"}},
    )
    def get_subscriptions(
        session: DatabaseSession,
        current_user: CurrentUser,
        search: str | None = Query(
            default=None,
            max_length=100,
            description="Case-insensitive substring matched against service or category.",
        ),
        sort: Literal["next_charge_date", "price", "service"] | None = Query(
            default=None,
            description="Sort by next_charge_date, price, or service.",
        ),
        order: Literal["asc", "desc"] = Query(
            default="asc",
            description="Sort direction: asc or desc.",
        ),
    ):
        return list_subscriptions(
            session,
            today(),
            current_user.id,
            search=search,
            sort=sort,
            order=order,
            rate_fetcher=rate_fetcher or fetch_rate,
        )

    @app.get(
        "/subscriptions/{subscription_id}",
        response_model=SubscriptionOutput,
        tags=["Subscriptions"],
        operation_id="readSubscription",
        summary="Read a subscription",
        responses={
            404: {"model": Error, "description": "Subscription not found"},
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def get_subscription(
        subscription_id: int, session: DatabaseSession, current_user: CurrentUser
    ):
        return read_subscription(session, subscription_id, today(), current_user.id)

    @app.get(
        "/categories",
        response_model=list[Category],
        tags=["Categories"],
        operation_id="listCategories",
        summary="List categories",
        responses={422: {"model": Error, "description": "Invalid input"}},
    )
    def get_categories(session: DatabaseSession, _current_user: CurrentUser):
        return list_categories(session)

    @app.get(
        "/catalog",
        response_model=list[CatalogItem],
        tags=["Catalog"],
        operation_id="listCatalog",
        summary="List catalog services",
        responses={422: {"model": Error, "description": "Invalid input"}},
    )
    def get_catalog(session: DatabaseSession, _current_user: CurrentUser):
        return list_catalog(session)

    @app.get(
        "/settings",
        response_model=SettingsOutput,
        tags=["Settings"],
        operation_id="readSettings",
        summary="Read settings",
        responses={422: {"model": Error, "description": "Invalid input"}},
    )
    def get_settings(session: DatabaseSession, current_user: CurrentUser):
        return read_settings(session, current_user.id)

    @app.patch(
        "/settings",
        response_model=SettingsOutput,
        tags=["Settings"],
        operation_id="updateSettings",
        summary="Update settings",
        responses={422: {"model": Error, "description": "Invalid input"}},
    )
    def patch_settings(
        payload: SettingsUpdate, session: DatabaseSession, current_user: CurrentUser
    ):
        return update_settings(session, payload, current_user.id)

    @app.get(
        "/notifications",
        response_model=NotificationOutput,
        tags=["Notifications"],
        operation_id="listNotifications",
        summary="List notifications",
        responses={422: {"model": Error, "description": "Invalid input"}},
    )
    def get_notifications(session: DatabaseSession, current_user: CurrentUser):
        return list_notifications(session, today(), current_user.id)

    @app.post(
        "/notifications/{subscription_id}/dismiss",
        response_model=NotificationOutput,
        tags=["Notifications"],
        operation_id="dismissNotification",
        summary="Dismiss a notification",
        responses={
            404: {"model": Error, "description": "Subscription not found"},
            409: {"model": Error, "description": "No current notification to dismiss"},
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def post_dismiss_notification(
        subscription_id: int, session: DatabaseSession, current_user: CurrentUser
    ):
        return dismiss_notification(session, subscription_id, today(), current_user.id)

    @app.get(
        "/history",
        response_model=HistoryOutput,
        tags=["History"],
        operation_id="listHistory",
        summary="List payment history",
        responses={422: {"model": Error, "description": "Invalid input"}},
    )
    def get_history(
        session: DatabaseSession, current_user: CurrentUser, type: str | None = None
    ):
        return list_history(session, type, today(), current_user.id)

    @app.post(
        "/subscriptions",
        response_model=SubscriptionOutput,
        status_code=201,
        tags=["Subscriptions"],
        operation_id="createSubscription",
        summary="Create a subscription",
        responses={
            422: {"model": Error, "description": "Invalid input or business rule violated"},
            201: {
                "headers": {
                    "Location": {
                        "description": "Relative URL of the created resource",
                        "schema": {"type": "string"},
                    }
                }
            },
        },
    )
    def post_subscription(
        payload: SubscriptionInput,
        response: Response,
        session: DatabaseSession,
        current_user: CurrentUser,
    ):
        result = create_subscription(session, payload, today(), current_user.id)
        response.headers["Location"] = f"/subscriptions/{result.id}"
        return result

    @app.patch(
        "/subscriptions/{subscription_id}",
        response_model=SubscriptionOutput,
        tags=["Subscriptions"],
        operation_id="editSubscription",
        summary="Edit a subscription",
        responses={
            404: {"model": Error, "description": "Subscription not found"},
            409: {"model": Error, "description": "Subscription is cancelled"},
            422: {"model": Error, "description": "Invalid input or business rule violated"},
        },
    )
    def patch_subscription(
        subscription_id: int,
        payload: SubscriptionUpdate,
        session: DatabaseSession,
        current_user: CurrentUser,
    ):
        return edit_subscription(session, subscription_id, payload, today(), current_user.id)

    @app.post(
        "/subscriptions/{subscription_id}/payments",
        response_model=PaymentOutput,
        status_code=201,
        tags=["Payments"],
        operation_id="createPayment",
        summary="Mark a subscription as paid",
        responses={
            404: {"model": Error, "description": "Subscription not found"},
            409: {"model": Error, "description": "Payment cannot be recorded"},
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def post_payment(
        subscription_id: int, session: DatabaseSession, current_user: CurrentUser
    ):
        return mark_subscription_paid(session, subscription_id, today(), current_user.id)

    @app.post(
        "/subscriptions/{subscription_id}/cancel",
        response_model=SubscriptionOutput,
        tags=["Subscriptions"],
        operation_id="cancelSubscription",
        summary="Cancel a subscription",
        responses={
            404: {"model": Error, "description": "Subscription not found"},
            409: {"model": Error, "description": "Subscription is already cancelled"},
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def post_cancel(
        subscription_id: int, session: DatabaseSession, current_user: CurrentUser
    ):
        return cancel_subscription(session, subscription_id, today(), current_user.id)

    @app.delete(
        "/subscriptions/{subscription_id}",
        status_code=204,
        tags=["Subscriptions"],
        operation_id="deleteSubscription",
        summary="Delete a subscription",
        responses={
            404: {"model": Error, "description": "Subscription not found"},
            422: {"model": Error, "description": "Invalid input"},
        },
    )
    def remove_subscription(
        subscription_id: int, session: DatabaseSession, current_user: CurrentUser
    ):
        delete_subscription(session, subscription_id, today(), current_user.id)

    return app


app = create_app(
    Path(os.environ.get("PAYALL_DB", Path(__file__).parent / "data" / "payall.sqlite"))
)
