from datetime import datetime
from typing import Any, Final

from sqlalchemy import Function, func
from sqlalchemy.orm import Mapped, mapped_column

from .portable import timestamp_type

NOW_FUNC: Final[Function[Any]] = func.now()


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        timestamp_type,
        server_default=NOW_FUNC,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        timestamp_type,
        server_default=NOW_FUNC,
        onupdate=NOW_FUNC,
        nullable=False,
    )
