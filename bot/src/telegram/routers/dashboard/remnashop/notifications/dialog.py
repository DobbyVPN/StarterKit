from aiogram_dialog import Dialog, Window
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.text import Const, Format
from magic_filter import F

from src.core.enums import BannerName, SystemNotificationType, UserNotificationType
from src.telegram.keyboards import main_menu_button
from src.telegram.states import DashboardRemnashop, RemnashopNotifications
from src.telegram.widgets import Banner, I18nFormat, IgnoreUpdate
from src.telegram.widgets.kbd import Button, Cancel, Column, Row, Select, Start, SwitchTo
from src.telegram.widgets.setting_style import enabled_style

from .getters import (
    seller_alerts_getter,
    system_default_route_getter,
    system_route_getter,
    system_type_getter,
    system_types_getter,
    user_types_getter,
)
from .handlers import (
    on_default_route_chat_id_input,
    on_default_route_clear,
    on_default_route_thread_id_input,
    on_route_chat_id_input,
    on_route_clear,
    on_route_thread_id_input,
    on_seller_alert,
    on_system_type_select,
    on_system_type_toggle,
    on_user_type_select,
)

notifications = Window(
    Banner(BannerName.DASHBOARD, "notifications"),
    I18nFormat("msg-notifications-main"),
    Row(
        SwitchTo(
            text=I18nFormat("btn-notifications.user"),
            id="users",
            state=RemnashopNotifications.USER,
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-notifications.system"),
            id="system",
            state=RemnashopNotifications.SYSTEM,
        ),
    ),
    Row(
        Start(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=DashboardRemnashop.MAIN,
        ),
        *main_menu_button,
    ),
    IgnoreUpdate(),
    state=RemnashopNotifications.MAIN,
)

user = Window(
    Banner(BannerName.DASHBOARD, "notifications"),
    I18nFormat("msg-notifications-user"),
    Column(
        Select(
            style=enabled_style(F["item"]["enabled"]),
            text=I18nFormat(
                "btn-notifications.user-choice",
                notification_type=F["item"]["notification_type"],
                enabled=F["item"]["enabled"],
            ),
            id="type_select",
            item_id_getter=lambda item: item["notification_type"],
            items="types",
            type_factory=UserNotificationType,
            on_click=on_user_type_select,
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopNotifications.MAIN,
        ),
    ),
    IgnoreUpdate(),
    state=RemnashopNotifications.USER,
    getter=user_types_getter,
)

system = Window(
    Banner(BannerName.DASHBOARD, "notifications"),
    I18nFormat("msg-notifications-system"),
    Row(
        SwitchTo(
            text=I18nFormat("btn-notifications.default-route"),
            id="default_route",
            state=RemnashopNotifications.SYSTEM_DEFAULT_ROUTE,
        ),
    ),
    Column(
        Select(
            style=enabled_style(F["item"]["enabled"]),
            text=I18nFormat(
                "btn-notifications.system-choice",
                notification_type=F["item"]["notification_type"],
                enabled=F["item"]["enabled"],
                has_route=F["item"]["has_route"],
            ),
            id="type_select",
            item_id_getter=lambda item: item["notification_type"],
            items="types",
            type_factory=SystemNotificationType,
            on_click=on_system_type_select,
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopNotifications.MAIN,
        ),
    ),
    IgnoreUpdate(),
    state=RemnashopNotifications.SYSTEM,
    getter=system_types_getter,
)

system_type = Window(
    Banner(BannerName.DASHBOARD, "notifications"),
    I18nFormat("msg-notifications-system-type"),
    Row(
        Button(
            style=enabled_style(F["is_active"]),
            text=I18nFormat("btn-notifications.active-toggle"),
            id="toggle",
            on_click=on_system_type_toggle,
            when=F["can_toggle"],
        ),
        SwitchTo(
            text=I18nFormat("btn-notifications.route"),
            id="route",
            state=RemnashopNotifications.SYSTEM_ROUTE,
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopNotifications.SYSTEM,
        ),
    ),
    IgnoreUpdate(),
    state=RemnashopNotifications.SYSTEM_TYPE,
    getter=system_type_getter,
)

system_route = Window(
    Banner(BannerName.DASHBOARD, "notifications"),
    I18nFormat("msg-notifications-system-route"),
    Row(
        SwitchTo(
            text=I18nFormat("btn-notifications.chat-id"),
            id="edit_chat",
            state=RemnashopNotifications.SYSTEM_ROUTE_CHAT_ID,
        ),
        SwitchTo(
            text=I18nFormat("btn-notifications.thread-id"),
            id="edit_thread",
            state=RemnashopNotifications.SYSTEM_ROUTE_THREAD_ID,
        ),
    ),
    Row(
        Button(
            text=I18nFormat("btn-notifications.route-clear"),
            id="clear_route",
            on_click=on_route_clear,
            when=F["has_route"],
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopNotifications.SYSTEM_TYPE,
        ),
    ),
    IgnoreUpdate(),
    state=RemnashopNotifications.SYSTEM_ROUTE,
    getter=system_route_getter,
)

system_route_chat_id = Window(
    Banner(BannerName.DASHBOARD, "notifications"),
    I18nFormat("msg-notifications-system-route-chat-id"),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopNotifications.SYSTEM_ROUTE,
        ),
    ),
    MessageInput(func=on_route_chat_id_input),
    IgnoreUpdate(),
    state=RemnashopNotifications.SYSTEM_ROUTE_CHAT_ID,
    getter=system_route_getter,
)

system_route_thread_id = Window(
    Banner(BannerName.DASHBOARD, "notifications"),
    I18nFormat("msg-notifications-system-route-thread-id"),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopNotifications.SYSTEM_ROUTE,
        ),
    ),
    MessageInput(func=on_route_thread_id_input),
    IgnoreUpdate(),
    state=RemnashopNotifications.SYSTEM_ROUTE_THREAD_ID,
    getter=system_route_getter,
)

system_default_route = Window(
    Banner(BannerName.DASHBOARD, "notifications"),
    I18nFormat("msg-notifications-system-default-route"),
    Row(
        SwitchTo(
            text=I18nFormat("btn-notifications.chat-id"),
            id="edit_chat",
            state=RemnashopNotifications.SYSTEM_DEFAULT_ROUTE_CHAT_ID,
        ),
        SwitchTo(
            text=I18nFormat("btn-notifications.thread-id"),
            id="edit_thread",
            state=RemnashopNotifications.SYSTEM_DEFAULT_ROUTE_THREAD_ID,
        ),
    ),
    Row(
        Button(
            text=I18nFormat("btn-notifications.route-clear"),
            id="clear_route",
            on_click=on_default_route_clear,
            when=F["has_route"],
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopNotifications.SYSTEM,
        ),
    ),
    IgnoreUpdate(),
    state=RemnashopNotifications.SYSTEM_DEFAULT_ROUTE,
    getter=system_default_route_getter,
)

system_default_route_chat_id = Window(
    Banner(BannerName.DASHBOARD, "notifications"),
    I18nFormat("msg-notifications-system-route-chat-id"),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopNotifications.SYSTEM_DEFAULT_ROUTE,
        ),
    ),
    MessageInput(func=on_default_route_chat_id_input),
    IgnoreUpdate(),
    state=RemnashopNotifications.SYSTEM_DEFAULT_ROUTE_CHAT_ID,
    getter=system_default_route_getter,
)

system_default_route_thread_id = Window(
    Banner(BannerName.DASHBOARD, "notifications"),
    I18nFormat("msg-notifications-system-route-thread-id"),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopNotifications.SYSTEM_DEFAULT_ROUTE,
        ),
    ),
    MessageInput(func=on_default_route_thread_id_input),
    IgnoreUpdate(),
    state=RemnashopNotifications.SYSTEM_DEFAULT_ROUTE_THREAD_ID,
    getter=system_default_route_getter,
)

seller = Window(
    Banner(BannerName.DASHBOARD, "notifications"),
    Const(
        "<b>Уведомления для администраторов</b>\n\n"
        "Нажмите на событие, чтобы включить или выключить сообщения о нём "
        "для всех администраторов и настроенных чатов. "
        "О версиях StarterKit сообщаем только владельцу.\n\n"
        "Сообщения клиентам, чеки и мониторинг работают независимо."
    ),
    Column(
        Select(
            text=Format("{item[label]}"),
            style=enabled_style(F["item"]["enabled"]),
            id="alert",
            item_id_getter=lambda item: item["kind"],
            items="alerts",
            type_factory=SystemNotificationType,
            on_click=on_seller_alert,
        ),
    ),
    Row(Cancel(text=I18nFormat("btn-back.general"), id="back"), *main_menu_button),
    IgnoreUpdate(),
    state=RemnashopNotifications.SELLER,
    getter=seller_alerts_getter,
)

router = Dialog(
    notifications,
    seller,
    user,
    system,
    system_type,
    system_route,
    system_route_chat_id,
    system_route_thread_id,
    system_default_route,
    system_default_route_chat_id,
    system_default_route_thread_id,
)
