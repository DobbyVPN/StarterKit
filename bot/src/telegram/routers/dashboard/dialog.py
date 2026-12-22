from aiogram_dialog import Dialog, StartMode, Window
from aiogram_dialog.widgets.input import MessageInput

from src.__version__ import __version__
from src.application.common.policy import Permission
from src.core.enums import BannerName
from src.telegram.keyboards import back_main_menu_button
from src.telegram.receipts import entry
from src.telegram.states import (
    Dashboard,
    DashboardAccess,
    DashboardBroadcast,
    DashboardPromocodes,
    DashboardRemnashop,
    DashboardStatistics,
    DashboardUsers,
    RemnashopNotifications,
)
from src.telegram.utils import require_permission
from src.telegram.widgets import Banner, I18nFormat, IgnoreUpdate
from src.telegram.widgets.kbd import Button, Row, Start

from .handlers import on_smart_search, on_transactions_list

dashboard = Window(
    Banner(BannerName.DASHBOARD, "dashboard", screen="admin"),
    I18nFormat("msg-dashboard-main", version=__version__),
    Row(
        Start(
            text=I18nFormat("btn-dashboard.statistics"),
            id="statistics",
            state=DashboardStatistics.MAIN,
            when=require_permission(Permission.VIEW_STATISTICS),
        ),
    ),
    Row(
        Start(
            text=I18nFormat("btn-dashboard.users"),
            id="users",
            state=DashboardUsers.MAIN,
            mode=StartMode.RESET_STACK,
            when=require_permission(Permission.VIEW_USERS),
        ),
        Button(
            text=I18nFormat("btn-dashboard.transactions"),
            id="transactions",
            on_click=on_transactions_list,
            when=require_permission(Permission.VIEW_STATISTICS),
        ),
    ),
    Row(entry(True)),
    Row(
        Start(
            text=I18nFormat("btn-remnashop.notifications"),
            id="seller_alerts",
            state=RemnashopNotifications.SELLER,
            when=require_permission(Permission.SETTINGS_NOTIFICATIONS),
        ),
    ),
    Row(
        Start(
            text=I18nFormat("btn-dashboard.broadcast"),
            id="broadcast",
            state=DashboardBroadcast.MAIN,
            mode=StartMode.RESET_STACK,
            when=require_permission(Permission.VIEW_BROADCAST),
        ),
        Start(
            text=I18nFormat("btn-dashboard.promocodes"),
            id="promocodes",
            state=DashboardPromocodes.MAIN,
            mode=StartMode.RESET_STACK,
            when=require_permission(Permission.VIEW_PROMOCODE),
        ),
    ),
    Row(
        Start(
            text=I18nFormat("btn-dashboard.access"),
            id="access",
            state=DashboardAccess.MAIN,
            mode=StartMode.RESET_STACK,
            when=require_permission(Permission.VIEW_ACCESS),
        ),
    ),
    Row(
        Start(
            text=I18nFormat("btn-dashboard.remnashop"),
            id="remnashop",
            state=DashboardRemnashop.MAIN,
            mode=StartMode.RESET_STACK,
            when=require_permission(Permission.VIEW_REMNASHOP),
        ),
    ),
    *back_main_menu_button,
    MessageInput(func=on_smart_search),
    IgnoreUpdate(),
    state=Dashboard.MAIN,
)

router = Dialog(dashboard)
