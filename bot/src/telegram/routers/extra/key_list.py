from aiogram import F, Router
from aiogram.types import CallbackQuery
from dishka import FromDishka
from loguru import logger

from src.application.common import TranslatorRunner
from src.application.dto import TelegramUserDto
from src.core.enums import Role
from src.infrastructure.dobby.backend import ExportTrigger
from src.infrastructure.dobby.export_job import UserExportJob
from src.infrastructure.dobby.key_delivery import CONFIRM_UPLOAD_PREFIX

router = Router(name=__name__)


@router.callback_query(F.data.startswith(CONFIRM_UPLOAD_PREFIX))
async def on_confirm_upload(
    callback: CallbackQuery,
    user: TelegramUserDto,
    job: FromDishka[UserExportJob],
    trigger: FromDishka[ExportTrigger],
    i18n: FromDishka[TranslatorRunner],
) -> None:
    """The owner's "upload anyway" on a key list the bot held after a large drop."""
    if user.role != Role.OWNER:
        await callback.answer()
        return
    digest = (callback.data or "").removeprefix(CONFIRM_UPLOAD_PREFIX)
    if await job.confirm(digest):
        logger.warning(f"{user.log} Confirmed the held key list '{digest}'")
        await trigger.request()
        await callback.answer(i18n.get("ntf-admin.keys-upload-confirmed"), show_alert=True)
    else:
        await callback.answer(i18n.get("ntf-admin.keys-upload-stale"), show_alert=True)
