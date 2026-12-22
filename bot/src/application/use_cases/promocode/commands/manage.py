import re
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from loguru import logger

from src.application.common import Interactor
from src.application.common.dao import PromocodeDao
from src.application.common.policy import Permission
from src.application.common.uow import UnitOfWork
from src.application.dto import PromocodeDto, UserDto
from src.core.enums import PromocodeAvailability, PromocodeRewardType


@dataclass(frozen=True)
class CreatePromocodeDto:
    code: str
    reward_type: PromocodeRewardType
    reward: Optional[int] = None
    plan_snapshot: Optional[dict] = None
    availability: PromocodeAvailability = PromocodeAvailability.ALL
    expires_at: Optional[datetime] = None
    max_activations: Optional[int] = None
    is_reusable: bool = False
    is_active: bool = True


class InvalidPromocodeError(ValueError):
    pass


def validate_fields(data: CreatePromocodeDto | PromocodeDto) -> None:
    # Existing programmatically generated codes can exceed the editor limit.
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", data.code):
        raise InvalidPromocodeError("Invalid code")
    if data.max_activations is not None and not 1 <= data.max_activations <= 2**31 - 1:
        raise InvalidPromocodeError("Invalid activation limit")
    if data.reward_type == PromocodeRewardType.TRIAL:
        if (
            data.is_reusable
            or data.availability == PromocodeAvailability.EXISTING
            or not data.reward
            or not 1 <= data.reward <= 9999
        ):
            raise InvalidPromocodeError("Expected a single-use trial with a positive duration")
    if data.reward_type == PromocodeRewardType.SUBSCRIPTION:
        if not data.plan_snapshot or data.plan_snapshot.get("duration") is None:
            raise InvalidPromocodeError("Missing subscription plan")
        return
    if data.reward is None or not 0 <= data.reward <= 2**31 - 1:
        raise InvalidPromocodeError("Invalid reward")
    if (
        data.reward_type
        in (PromocodeRewardType.PERSONAL_DISCOUNT, PromocodeRewardType.PURCHASE_DISCOUNT)
        and not 1 <= data.reward <= 100
    ):
        raise InvalidPromocodeError("Invalid discount")


class CreatePromocode(Interactor[CreatePromocodeDto, PromocodeDto]):
    required_permission = Permission.MANAGE_PROMOCODE

    def __init__(self, uow: UnitOfWork, promocode_dao: PromocodeDao) -> None:
        self.uow = uow
        self.promocode_dao = promocode_dao

    async def _execute(self, actor: UserDto, data: CreatePromocodeDto) -> PromocodeDto:
        validate_fields(data)
        existing = await self.promocode_dao.get_by_code(data.code)
        if existing:
            raise ValueError(f"Promocode with code '{data.code}' already exists")

        promo = PromocodeDto(
            code=data.code,
            is_active=data.is_active,
            reward_type=data.reward_type,
            reward=data.reward,
            plan_snapshot=data.plan_snapshot,
            availability=data.availability,
            expires_at=data.expires_at,
            max_activations=data.max_activations,
            is_reusable=data.is_reusable,
        )

        async with self.uow:
            created = await self.promocode_dao.create(promo)
            await self.uow.commit()

        logger.info(f"{actor.log} Created promocode '{data.code}'")
        return created


class UpdatePromocode(Interactor[PromocodeDto, Optional[PromocodeDto]]):
    required_permission = Permission.MANAGE_PROMOCODE

    def __init__(self, uow: UnitOfWork, promocode_dao: PromocodeDao) -> None:
        self.uow = uow
        self.promocode_dao = promocode_dao

    async def _execute(self, actor: UserDto, data: PromocodeDto) -> Optional[PromocodeDto]:
        validate_fields(data)
        existing = await self.promocode_dao.get_by_code(data.code)
        if existing and existing.id != data.id:
            raise ValueError("Duplicate code")
        async with self.uow:
            updated = await self.promocode_dao.update(data.as_fully_changed())
            await self.uow.commit()
        if updated:
            logger.info(f"{actor.log} Updated promocode id={data.id}")
        return updated


class DeletePromocode(Interactor[int, bool]):
    required_permission = Permission.MANAGE_PROMOCODE

    def __init__(self, uow: UnitOfWork, promocode_dao: PromocodeDao) -> None:
        self.uow = uow
        self.promocode_dao = promocode_dao

    async def _execute(self, actor: UserDto, promocode_id: int) -> bool:
        async with self.uow:
            deleted = await self.promocode_dao.delete(promocode_id)
            await self.uow.commit()
        if deleted:
            logger.info(f"{actor.log} Deleted promocode id={promocode_id}")
        return deleted
