"""Simulate the owner's explicit launch for tests that exercise active sales."""

from dishka import AsyncContainer

from src.application.common.dao import SettingsDao
from src.application.common.uow import UnitOfWork
from src.application.use_cases.settings.commands.defaults import CreateDefaultSettings


async def open_test_sales(request: AsyncContainer) -> None:
    await (await request.get(CreateDefaultSettings)).system()
    dao = await request.get(SettingsDao)
    uow = await request.get(UnitOfWork)
    async with uow:
        settings = await dao.get()
        settings.access.storefront = False
        settings.access.payments_allowed = True
        await dao.update(settings)
        await uow.commit()
