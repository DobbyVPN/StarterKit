"""Fresh sales database for offline migration checks. Never upgrade an existing file."""

from pathlib import Path

from sqlalchemy import Connection, create_engine
from sqlalchemy.engine import URL

from .models import BaseSql

# The ORM does not own the following tables and column. Keep their semantics
# aligned with sales revisions 0042, 0043, 0045 and 0046.
_SALES_DDL = (
    """CREATE UNIQUE INDEX uq_manual_user_name ON users(lower(name))
        WHERE auth_type='manual'""",
    """CREATE TABLE manual_access (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        revision BIGINT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('pending','granted','denied','revoked')),
        decided_by BIGINT,
        changed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE customer_milestones (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        trial_at DATETIME, configured_at DATETIME, connected_at DATETIME)""",
    """CREATE TABLE release_channels (
        channel TEXT PRIMARY KEY NOT NULL, version TEXT NOT NULL,
        announce BOOLEAN NOT NULL, published DATETIME NOT NULL,
        notes TEXT NOT NULL, assets JSON NOT NULL)""",
    """CREATE TABLE release_recipients (
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        channel TEXT NOT NULL, enabled BOOLEAN NOT NULL DEFAULT true,
        version TEXT NOT NULL DEFAULT '', PRIMARY KEY (user_id, channel))""",
    """CREATE TABLE key_delays (
        subscription_id INTEGER PRIMARY KEY REFERENCES subscriptions(id) ON DELETE CASCADE,
        warned_at DATETIME, promised_at DATETIME, credited_at DATETIME)""",
    "ALTER TABLE transactions ADD COLUMN awaiting_access_at DATETIME",
    """CREATE INDEX transactions_awaiting_access ON transactions(awaiting_access_at)
       WHERE awaiting_access_at IS NOT NULL""",
)


def create_schema(db: Connection) -> None:
    if db.dialect.name != "sqlite":
        raise ValueError("Expected SQLite")
    # Telegram callbacks can outlive an account. Do not assign deleted IDs again.
    for table in BaseSql.metadata.tables.values():
        table.dialect_options["sqlite"]["autoincrement"] = True
    BaseSql.metadata.create_all(db, checkfirst=False)
    for statement in _SALES_DDL:
        db.exec_driver_sql(statement)
    for name, operation, instant in (
        ("trial_started", "INSERT", "NEW.created_at"),
        ("trial_changed", "UPDATE OF is_trial", "CURRENT_TIMESTAMP"),
    ):
        db.exec_driver_sql(f"""
            CREATE TRIGGER {name} AFTER {operation} ON subscriptions
            WHEN NEW.is_trial BEGIN
                INSERT INTO customer_milestones(user_id, trial_at)
                VALUES (NEW.user_id, {instant})
                ON CONFLICT(user_id) DO UPDATE SET trial_at=excluded.trial_at
                WHERE trial_at IS NULL OR trial_at > excluded.trial_at;
            END
        """)


def create_sales_file(path: Path) -> None:
    """Exclusive creation protects existing databases from accidental reuse."""
    path.touch(mode=0o600, exist_ok=False)
    engine = create_engine(URL.create("sqlite", database=str(path)))
    try:
        with engine.connect() as db:
            db.exec_driver_sql("PRAGMA foreign_keys=ON")
            if db.exec_driver_sql("PRAGMA journal_mode=WAL").scalar_one() != "wal":
                raise RuntimeError("SQLite WAL unavailable")
            db.exec_driver_sql("PRAGMA synchronous=FULL")
            db.exec_driver_sql("BEGIN IMMEDIATE")
            create_schema(db)
            db.exec_driver_sql("PRAGMA user_version=1")
            db.commit()
    finally:
        engine.dispose()
