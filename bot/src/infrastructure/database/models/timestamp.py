from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import Function, func
from sqlalchemy.orm import Mapped, mapped_column

from .portable import timestamp_type

NOW_FUNC: Final[Function[Any]] = func.now()


def utc_now() -> datetime:
    # Preserve subsecond precision at the NPD enrollment boundary.
    return datetime.now(UTC)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        timestamp_type,
        default=utc_now,
        server_default=NOW_FUNC,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        timestamp_type,
        default=utc_now,
        server_default=NOW_FUNC,
        onupdate=utc_now,
        nullable=False,
    )
