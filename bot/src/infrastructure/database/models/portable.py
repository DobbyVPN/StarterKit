"""SQLite storage variants. Keep the existing PostgreSQL wire types."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ARRAY, JSON, DateTime, Integer, Text, TypeDecorator, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Dialect


class SQLiteUUID(TypeDecorator[UUID]):
    impl = Uuid
    cache_ok = True

    def process_bind_param(self, value: UUID | str | None, dialect: Dialect) -> UUID | None:
        return None if value is None else UUID(str(value))


class SQLiteTime(TypeDecorator[datetime]):
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | str | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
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


def encode_version(value: list[int]) -> str:
    if value and (
        len(value) != 3 or any(type(n) is not int or not 0 <= n <= 999999 for n in value)
    ):
        raise ValueError("Invalid version")
    return ".".join(f"{n:06d}" for n in value)


class SQLiteVersion(TypeDecorator[list[int]]):
    """Match PostgreSQL array ordering, including 1.10.0 after 1.9.9."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: list[int] | None, dialect: Dialect) -> str | None:
        return None if value is None else encode_version(value)

    def process_result_value(self, value: Any, dialect: Dialect) -> list[int] | None:
        return [int(n) for n in value.split(".")] if value else []


release_version = ARRAY(Integer).with_variant(SQLiteVersion(), "sqlite")
