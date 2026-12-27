"""SQLite storage variants. Keep the existing PostgreSQL wire types."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, DateTime, TypeDecorator
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Dialect


class SQLiteTime(TypeDecorator[datetime]):
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("An aware timestamp is required")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class SQLiteSquads(TypeDecorator[list[UUID]]):
    impl = JSON
    cache_ok = True

    def process_bind_param(self, value: list[UUID] | None, dialect: Dialect) -> Any:
        return None if value is None else [str(UUID(str(item))) for item in value]

    def process_result_value(self, value: Any, dialect: Dialect) -> list[UUID] | None:
        return None if value is None else [UUID(item) for item in value]


timestamp_type = DateTime(timezone=True).with_variant(SQLiteTime(), "sqlite")
document_type = JSONB().with_variant(JSON(), "sqlite")
