"""Exercise the sales ORM on a temporary SQLite file without touching seller data."""

from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from remnapy.enums import TrafficLimitStrategy
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from src.core.enums import Locale, Role, SubscriptionStatus
from src.infrastructure.database.models import BaseSql, Subscription, User
from src.infrastructure.database.sqlite_schema import create_sales_file
from src.infrastructure.database.sqlite_transfer import transfer, verify_access


async def test_sales_subscription_round_trip(tmp_path):
    path = tmp_path / "sales.sqlite"
    create_sales_file(path)
    with pytest.raises(FileExistsError):
        create_sales_file(path)
    engine = create_engine(f"sqlite:///{tmp_path / 'sales.sqlite'}")

    @event.listens_for(engine, "connect")
    def foreign_keys(db, _):
        db.execute("PRAGMA foreign_keys=ON")

    login, squad = uuid4(), uuid4()
    until = datetime(2028, 1, 1, 1, tzinfo=timezone(timedelta(hours=3)))
    with Session(engine) as db, db.begin():
        user = User(
            name="Synthetic",
            telegram_id=2**40,
            role=Role.USER,
            language=Locale.RU,
            personal_discount=0,
            purchase_discount=0,
            points=0,
            referral_code="sample",
            is_blocked=False,
            is_bot_blocked=False,
            is_rules_accepted=True,
            is_trial_available=True,
        )
        db.add(user)
        db.flush()
        subscription = Subscription(
            user_id=user.id,
            user_remna_id=login,
            internal_squads=[squad],
            external_squad=squad,
            expire_at=until,
            status=SubscriptionStatus.ACTIVE,
            is_trial=True,
            traffic_limit=0,
            device_limit=0,
            traffic_limit_strategy=next(iter(TrafficLimitStrategy)),
            url="synthetic",
            plan_snapshot={"days": 9, "free": True},
        )
        db.add(subscription)
        db.flush()
        user.current_subscription_id = subscription.id
    source = AsyncMock()
    row = (1, 2**40, False, 1, 1, login, until, "ACTIVE", "synthetic", True)
    source.fetch.return_value = [row]
    await verify_access(source, path)
    for index, value in [
        (1, 123),
        (5, uuid4()),
        (6, until + timedelta(days=1)),
        (7, "DISABLED"),
        (8, "other"),
    ]:
        changed = list(row)
        changed[index] = value
        source.fetch.return_value = [tuple(changed)]
        with pytest.raises(ValueError, match="changed during import"):
            await verify_access(source, path)
    source.fetch.return_value = []
    with pytest.raises(ValueError, match="count mismatch"):
        await verify_access(source, path)
    with Session(engine) as db:
        item = db.scalars(select(Subscription)).one()
        assert item.user.telegram_id == 2**40
        assert item.user.current_subscription_id == item.id
        assert item.expire_at == until.astimezone(UTC)
        assert item.created_at.tzinfo == UTC
        assert item.internal_squads == [squad] and item.external_squad == squad
        assert item.user_remna_id == login
        assert item.plan_snapshot == {"days": 9, "free": True}
        assert item.disabled_by_channel_leave is False
        first = db.scalar(text("SELECT trial_at FROM customer_milestones"))
        assert first
        item.is_trial = False
        db.flush()
        assert db.scalar(text("SELECT trial_at FROM customer_milestones")) == first
        assert db.scalar(text("PRAGMA journal_mode")) == "wal"
        assert not db.execute(text("PRAGMA foreign_key_check")).all()
        item.user_id = 999
        with pytest.raises(IntegrityError):
            db.flush()
    engine.dispose()


def test_postgres_schema_still_compiles():
    dialect = postgresql.dialect()
    for table in BaseSql.metadata.tables.values():
        ddl = str(CreateTable(table).compile(dialect=dialect))
        if table.name == "subscriptions":
            assert "JSONB" in ddl and "UUID[]" in ddl and "TIMESTAMP WITH TIME ZONE" in ddl


async def test_manual_import_rejects_billing_history(tmp_path, monkeypatch):
    monkeypatch.setenv("DOBBY_ACCESS_MODE", "manual")
    source = MagicMock()
    source.fetchval = AsyncMock(side_effect=["0046", True])
    destination = tmp_path / "rejected.sqlite"
    with pytest.raises(ValueError, match="billing history"):
        await transfer(source, destination)
    assert not destination.exists()
