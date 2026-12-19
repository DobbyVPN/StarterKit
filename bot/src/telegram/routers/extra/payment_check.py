import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from uuid import UUID

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, FSInputFile, Message
from aiogram_dialog import DialogManager
from aiogram_dialog.widgets.kbd import Button
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject as inject_dialog
from loguru import logger

from src.application.common import Notifier
from src.application.dto import MessagePayloadDto, TelegramUserDto
from src.core.branding import checkout_banner
from src.core.constants import CONFIG_KEY, USER_KEY
from src.core.enums import Deeplink
from src.infrastructure.dobby.payment_check import (
    NotYourPaymentError,
    PaymentStatusChecker,
    UserCheckResult,
)
from src.telegram.keyboards import get_buy_keyboard
from src.telegram.receipts import icon
from src.telegram.routers.menu.handlers import on_start_dialog

router = Router(name=__name__)


@asynccontextmanager
async def checking(message: Message | None, banner: Path | None = None) -> AsyncIterator[None]:
    """Only show progress during a real gateway check. Never block payment on a UI error."""
    progress = None
    if message and message.chat.type == "private":
        if banner:
            with suppress(TelegramAPIError, OSError):
                async with asyncio.timeout(5):
                    progress = await message.answer_photo(
                        FSInputFile(banner),
                        caption=icon("spin", "⏳") + " Ждём подтверждения платежа.",
                        parse_mode="HTML",
                        disable_notification=True,
                    )
        if progress is None:
            with suppress(TelegramAPIError):
                progress = await message.answer(
                    icon("spin", "⏳") + " <b>Проверяем оплату</b>",
                    parse_mode="HTML",
                    disable_notification=True,
                )
    try:
        yield
    finally:
        if progress:
            with suppress(TelegramAPIError):
                await progress.delete()


async def _report(user: TelegramUserDto, result: UserCheckResult, notifier: Notifier) -> bool:
    """Tells the user what the check found. Returns False when there was nothing to check."""
    if result.completed:
        # ProcessPayment already moved the user to the success screen.
        return True
    if result.pending or result.canceled:
        key = "payment-pending" if result.pending else "payment-canceled"
        await notifier.notify_user(
            user,
            payload=MessagePayloadDto(
                i18n_key=f"ntf-subscription.{key}",
                # Opens the purchase again; a recent unpaid payment is reused, so this leads
                # back to the same payment page.
                reply_markup=get_buy_keyboard(),
                delete_after=None,
            ),
        )
        return True
    return False


@router.message(
    CommandStart(deep_link=True, ignore_case=True),
    F.text.lower().endswith(f" {Deeplink.PAYMENT_RETURN}"),
)
async def on_payment_return(
    message: Message,
    user: TelegramUserDto,
    dialog_manager: DialogManager,
    checker: FromDishka[PaymentStatusChecker],
    notifier: FromDishka[Notifier],
) -> None:
    """The payment page sends the user back here: check their payments right away."""
    logger.info(f"{user.log} Returned from the payment page")
    banner = checkout_banner(
        "payment-check", user.language, dialog_manager.middleware_data[CONFIG_KEY].bot.use_banners
    )
    async with checking(message, banner):
        result = await checker.check_user(user.id)
    if not await _report(user, result, notifier):
        await on_start_dialog(user, dialog_manager)


@inject_dialog
async def on_paid_button(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    checker: FromDishka[PaymentStatusChecker],
    notifier: FromDishka[Notifier],
) -> None:
    """The "I paid" button on the payment message."""
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    logger.info(f"{user.log} Pressed 'I paid'")
    payment_id = dialog_manager.dialog_data.get("payment_id")
    try:
        banner = checkout_banner(
            "payment-check",
            user.language,
            dialog_manager.middleware_data[CONFIG_KEY].bot.use_banners,
        )
        async with checking(
            callback.message if isinstance(callback.message, Message) else None, banner
        ):
            result = await checker.check_user(
                user.id, UUID(str(payment_id)) if payment_id else None
            )
    except NotYourPaymentError:
        logger.warning(f"{user.log} Tried to check a payment that is not theirs")
        result = UserCheckResult()
    if not await _report(user, result, notifier):
        await notifier.notify_user(user, i18n_key="ntf-subscription.payment-not-found")
