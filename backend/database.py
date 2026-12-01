import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select

from models import Category, Subscription, User, UserSubscription
from auth import hash_password


def make_engine(database_file: Path, *, echo: bool = False):
    database_file.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        "sqlite:///" + database_file.resolve().as_posix(),
        connect_args={"check_same_thread": False},
        echo=echo,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def initialise(engine):
    _migrate_user_auth_columns(engine)
    SQLModel.metadata.create_all(engine)
    seed = json.loads(Path(__file__).with_name("seed.json").read_text(encoding="utf-8"))
    with Session(engine) as session, session.begin():
        user_data = seed["user"]
        _seed_user(session, user_data)
        for account in seed.get("team_accounts", []):
            _seed_user(session, account)

        existing_categories = {category.name for category in session.exec(select(Category)).all()}
        session.add_all(
            [Category(name=name) for name in seed["categories"] if name not in existing_categories]
        )
        session.flush()
        categories = {category.name: category.id for category in session.exec(select(Category)).all()}

        if session.exec(select(Subscription).limit(1)).first() is None:
            session.add_all(
                [
                    Subscription(
                        id=row["id"],
                        name=row["service"],
                        category_id=categories[row["category"]],
                        default_price_rappen=int(Decimal(str(row["default_price"])) * 100),
                        billing_period=row["billing_period"],
                    )
                    for row in seed["catalog"]
                ]
            )
            session.flush()

        if session.exec(select(UserSubscription).limit(1)).first() is None:
            user_subscriptions = []
            for source in seed["user_subscriptions"]:
                row = {**source}
                row["start_date"] = date.fromisoformat(row["start_date"])
                row["tracked_since"] = date.fromisoformat(row["tracked_since"])
                if row.get("auto_pay_since") is not None:
                    row["auto_pay_since"] = date.fromisoformat(row["auto_pay_since"])
                row["price_rappen"] = int(Decimal(str(row.pop("price"))) * 100)
                user_subscriptions.append(UserSubscription(**row))
            session.add_all(user_subscriptions)


def _migrate_user_auth_columns(engine) -> None:
    """Add auth columns for an existing local SQLite database, if needed."""
    with engine.begin() as connection:
        columns = {
            row[1]
            for row in connection.exec_driver_sql('PRAGMA table_info("user")').fetchall()
        }
        if not columns:
            return
        if "username" not in columns:
            connection.exec_driver_sql('ALTER TABLE "user" ADD COLUMN username TEXT')
        if "password_hash" not in columns:
            connection.exec_driver_sql(
                'ALTER TABLE "user" ADD COLUMN password_hash TEXT NOT NULL DEFAULT \'\''
            )
        if "role" not in columns:
            connection.exec_driver_sql(
                'ALTER TABLE "user" ADD COLUMN role TEXT NOT NULL DEFAULT \'admin\''
            )


def _seed_user(session: Session, user_data: dict) -> None:
    """Create an account once and safely fill credentials after an old-DB migration."""
    data = {**user_data}
    password = data.pop("password")
    data["username"] = data["username"].casefold()
    data["created_at"] = datetime.fromisoformat(data["created_at"].replace("Z", "+00:00"))
    user = session.get(User, data["id"])
    if user is None:
        session.add(User(**data, password_hash=hash_password(password)))
        return
    # Existing school/demo databases predate authentication. Do not overwrite a
    # password that a user has already changed, but initialise missing values.
    if not user.username:
        user.username = data["username"]
    if not user.password_hash:
        user.password_hash = hash_password(password)
    if not user.role:
        user.role = data.get("role", "admin")
    session.add(user)
