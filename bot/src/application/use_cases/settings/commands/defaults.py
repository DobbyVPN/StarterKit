from typing import Optional

from loguru import logger

from src.application.common import Interactor
from src.application.common.dao import PlanDao, SettingsDao
from src.application.common.uow import UnitOfWork
from src.application.dto import PlanDto, UserDto


class CreateDefaultSettings(Interactor[Optional[PlanDto], None]):
    required_permission = None

    def __init__(self, uow: UnitOfWork, settings_dao: SettingsDao, plans: PlanDao) -> None:
        self.plans = plans
        self.uow = uow
        self.settings_dao = settings_dao

    async def _execute(self, actor: UserDto, data: Optional[PlanDto]) -> None:
        async with self.uow:
            if await self.settings_dao.exists():
                return

            await self.settings_dao.create_default()
            if data is not None and not await self.plans.get_all():
                await self.plans.create(data)
            await self.uow.commit()

        logger.info("Created default settings")
