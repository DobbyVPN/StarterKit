from aiogram_dialog import Dialog, StartMode, Window
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.text import Const, Format
from magic_filter import F

from src.application.common.policy import Permission
from src.core.branding import personalize
from src.core.enums import AccessMode, BannerName
from src.telegram.keyboards import main_menu_button
from src.telegram.states import Dashboard, DashboardAccess
from src.telegram.utils import require_permission
from src.telegram.widgets import Banner, I18nFormat, IgnoreUpdate
from src.telegram.widgets.kbd import Button, Column, Row, Select, Start, SwitchTo

from .getters import access_getter, channel_getter, conditions_getter, rules_getter
from .handlers import (
    on_access_mode_select,
    on_channel_input,
    on_condition_toggle,
    on_payments_toggle,
    on_registration_toggle,
    on_rules_input,
    on_storefront_toggle,
)

access = Window(
    Banner(BannerName.DASHBOARD, "access"),
    Format("{access_summary}"),
    Const(
        "\nКлиенты видят тарифы, но не могут купить подписку или взять пробный период."
        " После выхода платежи нужно включить отдельно.",
        when=F["storefront"],
    ),
    Const(
        "\nЗакрытие регистрации не затронет текущих клиентов.",
        when=~F["storefront"] & ~F["maintenance"],
    ),
    Const(
        "\nКлючи продолжают работать. Сохранены настройки платежей и регистрации.",
        when=F["maintenance"],
    ),
    Button(
        text=I18nFormat("btn-access.payments-toggle", enabled=F["payments_allowed"]),
        id="payments",
        on_click=on_payments_toggle,
        when=~F["storefront"] & ~F["maintenance"],
    ),
    Button(
        text=I18nFormat("btn-access.registration-toggle", enabled=F["registration_allowed"]),
        id="registration",
        on_click=on_registration_toggle,
        when=~F["storefront"] & ~F["maintenance"],
    ),
    SwitchTo(
        text=I18nFormat("btn-access.conditions"),
        id="conditions",
        state=DashboardAccess.CONDITIONS,
        when=require_permission(Permission.SETTINGS_REQUIREMENT),
    ),
    SwitchTo(
        text=Const(personalize("[[icon:plans|📋]] Только просмотр тарифов")),
        id="preview",
        state=DashboardAccess.PREVIEW,
        when=F["owner"] & ~F["storefront"] & ~F["maintenance"],
    ),
    Button(
        text=Const("Выйти из режима просмотра"),
        id="stop_preview",
        on_click=on_storefront_toggle,
        when=F["owner"] & F["storefront"],
    ),
    Column(
        Select(
            text=I18nFormat(
                "btn-access.mode", access_mode=F["item"], maintenance=F["data"]["maintenance"]
            ),
            id="mode",
            item_id_getter=lambda item: item.value,
            items="modes",
            type_factory=AccessMode,
            on_click=on_access_mode_select,
        ),
        when=~F["storefront"],
    ),
    Row(
        Start(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=Dashboard.MAIN,
            mode=StartMode.RESET_STACK,
        ),
        *main_menu_button,
    ),
    IgnoreUpdate(),
    state=DashboardAccess.MAIN,
    getter=access_getter,
)

preview = Window(
    Banner(BannerName.DASHBOARD, "access"),
    Const(
        "<b>Включить только просмотр тарифов?</b>\n\n"
        "Регистрация откроется всем. Покупки и пробный доступ отключатся. "
        "Действующие ключи продолжат работать.\n\n"
        "После выхода регистрация останется открытой, а платежи нужно будет включить отдельно."
    ),
    Button(
        Const("Включить только просмотр"),
        id="start_preview",
        on_click=on_storefront_toggle,
        when=F["owner"],
    ),
    SwitchTo(Const("Отмена"), id="cancel_preview", state=DashboardAccess.MAIN),
    IgnoreUpdate(),
    state=DashboardAccess.PREVIEW,
    getter=access_getter,
)

conditions = Window(
    Banner(BannerName.DASHBOARD, "access"),
    I18nFormat("msg-access-conditions"),
    Column(
        SwitchTo(text=I18nFormat("btn-access.rules"), id="rules_edit", state=DashboardAccess.RULES),
        Button(
            text=I18nFormat("btn-access.rules-toggle", enabled=F["rules"]),
            id="rules",
            on_click=on_condition_toggle,
        ),
        SwitchTo(
            text=I18nFormat("btn-access.channel"), id="channel_edit", state=DashboardAccess.CHANNEL
        ),
        Button(
            text=I18nFormat("btn-access.channel-toggle", enabled=F["channel"]),
            id="channel",
            on_click=on_condition_toggle,
            when=F["configured"] | F["channel"],
        ),
        when=require_permission(Permission.SETTINGS_REQUIREMENT),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=DashboardAccess.MAIN,
        ),
    ),
    IgnoreUpdate(),
    state=DashboardAccess.CONDITIONS,
    getter=conditions_getter,
)

rules = Window(
    Banner(BannerName.DASHBOARD, "access"),
    I18nFormat("msg-access-rules"),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardAccess.CONDITIONS,
        ),
    ),
    MessageInput(func=on_rules_input),
    IgnoreUpdate(),
    state=DashboardAccess.RULES,
    getter=rules_getter,
)

channel = Window(
    Banner(BannerName.DASHBOARD, "access"),
    I18nFormat("msg-access-channel"),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardAccess.CONDITIONS,
        ),
    ),
    MessageInput(func=on_channel_input),
    IgnoreUpdate(),
    state=DashboardAccess.CHANNEL,
    getter=channel_getter,
)

router = Dialog(
    access,
    preview,
    conditions,
    rules,
    channel,
)
