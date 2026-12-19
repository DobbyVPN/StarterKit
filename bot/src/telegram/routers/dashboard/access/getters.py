from typing import Any

from aiogram_dialog import DialogManager
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from src.application.common.dao import SettingsDao
from src.core.constants import USER_KEY
from src.core.enums import AccessMode
from src.telegram.service_status import access_summary


@inject
async def access_getter(
    dialog_manager: DialogManager,
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    settings = await settings_dao.get()
    current_access_mode = settings.access.mode
    maintenance = current_access_mode == AccessMode.RESTRICTED
    if maintenance:
        available_modes = [AccessMode.PUBLIC]
        if settings.access.registration_allowed:
            available_modes.append(AccessMode.INVITED)
    else:
        available_modes = [AccessMode.RESTRICTED]
        if settings.access.registration_allowed:
            available_modes.insert(
                0,
                AccessMode.PUBLIC
                if current_access_mode == AccessMode.INVITED
                else AccessMode.INVITED,
            )

    return {
        "access_summary": access_summary(settings.access),
        "storefront": settings.access.storefront,
        "owner": dialog_manager.middleware_data[USER_KEY].is_owner,
        "payments_allowed": settings.access.payments_allowed,
        "registration_allowed": settings.access.registration_allowed,
        "maintenance": maintenance,
        "access_mode": current_access_mode,
        "modes": available_modes,
    }


@inject
async def conditions_getter(
    dialog_manager: DialogManager,
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    settings = await settings_dao.get()

    return {
        "rules": settings.requirements.rules_required,
        "channel": settings.requirements.channel_required,
        "configured": settings.requirements.channel_has_username
        or bool(settings.requirements.channel_url and settings.requirements.channel_id),
    }


@inject
async def rules_getter(
    dialog_manager: DialogManager,
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    settings = await settings_dao.get()

    return {
        "rules_url": settings.requirements.rules_url,
    }


@inject
async def channel_getter(
    dialog_manager: DialogManager,
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    settings = await settings_dao.get()

    return {
        "channel_url": settings.requirements.channel_url,
        "channel_id": (settings.requirements.channel_id or False)
        if not settings.requirements.channel_has_username
        else False,
    }
