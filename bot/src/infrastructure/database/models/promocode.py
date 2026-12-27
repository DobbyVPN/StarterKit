from datetime import datetime
from typing import Any, Optional

from sqlalchemy import ForeignKey, Integer, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.enums import PromocodeAvailability, PromocodeRewardType

from .base import BaseSql
from .portable import document_type, timestamp_type
from .timestamp import TimestampMixin


class Promocode(BaseSql, TimestampMixin):
    __tablename__ = "promocodes"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(unique=True, index=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False)

    reward_type: Mapped[PromocodeRewardType]
    reward: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    plan_snapshot: Mapped[Optional[dict[str, Any]]] = mapped_column(document_type, nullable=True)

    availability: Mapped[PromocodeAvailability]

    expires_at: Mapped[Optional[datetime]] = mapped_column(timestamp_type, nullable=True)
    max_activations: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_reusable: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))

    activations: Mapped[list["PromocodeActivation"]] = relationship(
        back_populates="promocode",
        cascade="all, delete-orphan",
        lazy="noload",
    )


class PromocodeActivation(BaseSql):
    __tablename__ = "promocode_activations"

    id: Mapped[int] = mapped_column(primary_key=True)
    promocode_id: Mapped[int] = mapped_column(
        ForeignKey("promocodes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    activated_at: Mapped[datetime] = mapped_column(
        timestamp_type,
        nullable=False,
        server_default=func.now(),
    )

    promocode: Mapped["Promocode"] = relationship(back_populates="activations")
