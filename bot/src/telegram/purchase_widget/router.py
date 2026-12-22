from aiogram import F, Router
from aiogram.types import CallbackQuery, Message, WidgetQuery
from aiogram_dialog import DialogManager
from dishka import FromDishka
from loguru import logger

from src.application.common.dao import SubscriptionDao
from src.application.dto import TelegramUserDto
from src.telegram import service_info

from .model import parse_query
from .service import CALLBACK_PRIVACY, CALLBACK_TERMS, CALLBACK_TEXT_PURCHASE, PurchaseWidget

router = Router(name=__name__)


@router.widget_query()
async def on_widget_query(
    query: WidgetQuery, user: TelegramUserDto, widget: FromDishka[PurchaseWidget]
) -> None:
    parsed = parse_query(query.data)
    if parsed is None or query.chat is None or query.message_id is None:
        logger.warning(f"{user.log} Unknown widget query '{query.data}'")
        await query.answer()
        return
    if user.is_blocked:
        await query.answer()
        return
    answer = await widget.handle(user, query.chat.id, query.message_id, parsed)
    await query.answer(data=answer)


@router.callback_query(F.data == CALLBACK_TEXT_PURCHASE)
async def on_text_purchase(
    callback: CallbackQuery,
    user: TelegramUserDto,
    dialog_manager: DialogManager,
    subscription_dao: FromDishka[SubscriptionDao],
) -> None:
    """The button under the widget: the usual screens, for apps that cannot draw widgets."""
    # Imported here: the menu routers import this package for the "Buy" button.
    from src.telegram.routers.menu.handlers import start_text_purchase  # noqa: PLC0415

    await callback.answer()
    await start_text_purchase(dialog_manager, user, subscription_dao)


@router.callback_query(F.data == CALLBACK_PRIVACY)
async def on_privacy(callback: CallbackQuery) -> None:
    message = callback.message
    if (
        not service_info.PRIVACY
        or not isinstance(message, Message)
        or message.chat.type != "private"
    ):
        await callback.answer("Политика недоступна")
        return
    await callback.answer()
    await message.answer(service_info.PRIVACY, parse_mode="HTML", disable_web_page_preview=True)


@router.callback_query(F.data == CALLBACK_TERMS)
async def on_terms(callback: CallbackQuery) -> None:
    message = callback.message
    if not service_info.TERMS or not isinstance(message, Message) or message.chat.type != "private":
        await callback.answer("Условия недоступны")
        return
    await callback.answer()
    await message.answer(service_info.TERMS, parse_mode="HTML", disable_web_page_preview=True)
