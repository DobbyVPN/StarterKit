"""Read-only catalogue. No checkout state, gateway, URL or payment identifier."""

from html import escape
from typing import Any

from aiogram.enums import ButtonStyle
from aiogram.types import CallbackQuery
from aiogram_dialog import DialogManager, Window
from aiogram_dialog.widgets.kbd import Button as BaseButton
from aiogram_dialog.widgets.kbd import Select as BaseSelect
from aiogram_dialog.widgets.style import Style
from aiogram_dialog.widgets.text import Const, Format
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from magic_filter import F

from src.application.common import TranslatorRunner
from src.application.common.dao import SettingsDao
from src.application.dto import TelegramUserDto
from src.application.services import PricingService
from src.application.use_cases.user.queries.plans import GetAvailablePlans
from src.core.enums import BannerName, Currency
from src.telegram.states import MainMenu
from src.telegram.tariff import term_label
from src.telegram.widgets import Banner, I18nFormat, IgnoreUpdate
from src.telegram.widgets.kbd import Button, Column, Select, SwitchTo


@inject
async def catalogue(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    settings_dao: FromDishka[SettingsDao],
    plans: FromDishka[GetAvailablePlans],
    pricing: FromDishka[PricingService],
    i18n: FromDishka[TranslatorRunner],
    **kwargs: Any,
) -> dict[str, Any]:
    settings = await settings_dao.get()
    currency = settings.default_currency
    offers = []
    if settings.access.storefront:
        available = [p for p in await plans.system(user) if not p.is_trial]
        for plan in available:
            name = i18n.get(plan.name)
            for term in sorted(plan.durations, key=lambda t: t.days):
                if not any(p.currency == currency for p in term.prices):
                    continue
                amount = pricing.calculate(user, term.get_price(currency), currency).final_amount
                label = (
                    term_label(plan, term, amount)
                    if currency == Currency.RUB
                    else f"{term.days} дн. · {amount} {currency.symbol}"
                )
                offers.append(
                    {
                        "id": f"{plan.id}_{term.days}",
                        "label": label if len(available) == 1 else f"{name} · {label}",
                        "summary": f"<b>{escape(name)}</b>\n{escape(label)}",
                        "total": f"{amount:.2f}".removesuffix(".00") + f" {currency.symbol}",
                    }
                )
    selected = dialog_manager.dialog_data.get("preview_term")
    order = next((o for o in offers if o["id"] == selected), None)
    return {
        "offers": offers,
        "valid": bool(order),
        "summary": order["summary"] if order else "Предложение изменилось. Вернитесь в меню.",
        "total": order["total"] if order else "",
    }


async def choose(
    callback: CallbackQuery, widget: BaseSelect, manager: DialogManager, item: str
) -> None:
    manager.dialog_data["preview_term"] = item
    await manager.switch_to(MainMenu.PREVIEW_ORDER)


async def unavailable(callback: CallbackQuery, widget: BaseButton, manager: DialogManager) -> None:
    await callback.answer(
        "Скоро открытие! Мы завершаем подключение платёжной системы. "
        "Оформить подписку можно будет чуть позже.",
        show_alert=True,
    )


catalogue_window = Window(
    Banner(BannerName.SUBSCRIPTION, "storefront", screen="purchase"),
    Const("<b>Выберите срок подписки</b>", when=F["offers"]),
    Const("Сейчас нет доступных тарифов.", when=~F["offers"]),
    Column(
        Select(
            text=Format("{item[label]}"),
            id="view_term",
            items="offers",
            item_id_getter=lambda item: item["id"],
            on_click=choose,
        )
    ),
    SwitchTo(text=I18nFormat("btn-back.general"), id="view_home", state=MainMenu.MAIN),
    IgnoreUpdate(),
    state=MainMenu.STOREFRONT,
    getter=catalogue,
)

order_window = Window(
    Banner(BannerName.SUBSCRIPTION, "preview_order", screen="purchase"),
    Format("<b>Ваш заказ</b>\n\n{summary}"),
    Const("\nОплата откроется чуть позже. Деньги не спишутся.", when=F["valid"]),
    Button(
        text=Format("Оплатить · {total}"),
        id="view_pay",
        on_click=unavailable,
        style=Style(ButtonStyle.SUCCESS),
        when=F["valid"],
    ),
    SwitchTo(text=I18nFormat("btn-back.general"), id="view_back", state=MainMenu.STOREFRONT),
    SwitchTo(text=Const("Главное меню"), id="view_menu", state=MainMenu.MAIN),
    IgnoreUpdate(),
    state=MainMenu.PREVIEW_ORDER,
    getter=catalogue,
)
