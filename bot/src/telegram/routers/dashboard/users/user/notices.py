from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from loguru import logger

from src.application.common import Notifier
from src.application.dto import MessagePayloadDto, SubscriptionDto, UserDto
from src.core.constants import GOTO_PREFIX
from src.telegram.states import MainMenu

_MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


async def notify_admin_grant(
    notifier: Notifier,
    actor: UserDto,
    target: UserDto,
    subscription: SubscriptionDto,
    days: int,
    *,
    extended: bool,
) -> None:
    if (
        actor.id == target.id
        or not target.telegram_id
        or target.is_bot_blocked
        or target.is_blocked
        or not subscription.is_active
        or (extended and subscription.is_unlimited)
        or (days <= 0 and not subscription.is_unlimited)
    ):
        return

    payload = MessagePayloadDto(
        i18n_key="ntf-admin-access-unlimited",
        delete_after=None,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="btn-admin-access-open",
                        callback_data=f"{GOTO_PREFIX}{MainMenu.MAIN.state}",
                    )
                ]
            ]
        ),
    )
    if not subscription.is_unlimited:
        expiry = subscription.expire_at
        payload.i18n_key = "ntf-admin-access-extended" if extended else "ntf-admin-access-granted"
        payload.i18n_kwargs = {
            "days": days,
            "expiry": f"{expiry.day} {_MONTHS[expiry.month - 1]} {expiry.year}",
        }

    # The grant has already committed. Delivery failure must never retry it.
    try:
        if await notifier.notify_user(target, payload=payload) is not None:
            return
    except Exception:
        logger.warning("Admin access notification failed after commit")
        return
    logger.warning("Admin access notification was not delivered")
