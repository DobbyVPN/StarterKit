from aiogram.enums import ButtonStyle
from aiogram_dialog import Dialog, StartMode
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.style import Style
from aiogram_dialog.widgets.text import Const, Format
from magic_filter import F

from src.application.common.policy import Permission
from src.core.branding import personalize
from src.core.constants import INLINE_QUERY_INVITE
from src.core.enums import BannerName
from src.telegram.keyboards import build_buttons_row
from src.telegram.receipts import entry
from src.telegram.routers.dashboard.handlers import on_smart_search, on_transactions_list
from src.telegram.service_info import INFORMATION, PRIVACY, TERMS
from src.telegram.states import (
    Dashboard,
    DashboardBroadcast,
    DashboardPromocodes,
    DashboardUsers,
    MainMenu,
    RemnashopGateways,
    RemnashopPlans,
    Subscription,
)
from src.telegram.utils import require_permission
from src.telegram.widgets import Banner, I18nFormat, IgnoreUpdate
from src.telegram.widgets.kbd import (
    Button,
    CopyText,
    Group,
    Row,
    Start,
    SwitchInlineQueryChosenChatButton,
    SwitchTo,
    Url,
    WebApp,
)
from src.telegram.window import Window

from .getters import connect_getter, invite_getter, menu_getter
from .handlers import (
    PERIODS,
    alert_getter,
    on_buy,
    on_client_view_off,
    on_client_view_on,
    on_get_trial,
    on_gift_self,
    on_invite,
    on_monitor,
    on_overview,
    on_reset_referral_code,
    on_text_button_click,
    on_withdraw_points,
    overview_getter,
    select_period,
    toggle_app_alerts,
)
from .storefront import catalogue_window, order_window

custom_buttons = (
    build_buttons_row(1, text_on_click=on_text_button_click),
    build_buttons_row(2, text_on_click=on_text_button_click),
    build_buttons_row(3, text_on_click=on_text_button_click),
)

support_button = Url(
    text=I18nFormat("btn-menu.support"),
    id="support",
    url=Format("{support_url}"),
)

# One screen whose text and buttons follow the subscription: none, active, expired, paused.
menu = Window(
    Banner(BannerName.MENU, "home"),
    I18nFormat("msg-client-mode", when=F["client_mode"]),
    I18nFormat("msg-main-menu", when=~F["admin_view"]),
    I18nFormat("msg-admin-home", when=F["admin_view"]),
    Format("{monitor_line}", when=F["admin_view"] & F["monitor_line"]),
    Const(
        "\nМожно посмотреть тарифы. Оплата и пробный доступ пока недоступны.",
        when=F["storefront"] & ~F["admin_view"],
    ),
    # Client screen (also for an admin viewing as a client)
    Group(
        # No subscription
        Row(
            Button(
                text=I18nFormat("btn-menu.trial", value=F["free_trial_days"]),
                id="trial_free",
                on_click=on_get_trial,
                when=F["trial_available"] & F["trial_is_free"],
                style=Style(ButtonStyle.SUCCESS),
            ),
            Button(
                text=I18nFormat("btn-menu.trial-paid"),
                id="trial_paid",
                on_click=on_get_trial,
                when=F["trial_available"] & ~F["trial_is_free"],
                style=Style(ButtonStyle.SUCCESS),
            ),
            when=F["sub_state"] == "NONE",
        ),
        Row(
            Button(
                text=I18nFormat("btn-menu.buy"),
                id="buy",
                when=~F["storefront"],
                style=Style(ButtonStyle.PRIMARY),
                on_click=on_buy,
            ),
            Button(
                text=Const("Посмотреть тарифы"),
                id="preview_plans",
                when=F["storefront"],
                style=Style(ButtonStyle.PRIMARY),
                on_click=on_buy,
            ),
            when=F["sub_state"] == "NONE",
        ),
        Row(
            SwitchTo(
                text=I18nFormat("btn-menu.how-it-works"),
                id="how_it_works",
                state=MainMenu.HOW_IT_WORKS,
            ),
            when=F["sub_state"] == "NONE",
        ),
        Row(
            CopyText(text=I18nFormat("btn-connect.copy-key"), copy_text=Format("{sub_key}")),
            when=(F["sub_state"] == "ACTIVE") & F["key_issued"] & (F["sub_key"].len() <= 256),
        ),
        Row(
            SwitchTo(
                text=I18nFormat("btn-menu.download"),
                id="download",
                state=MainMenu.DOWNLOAD,
                style=Style(ButtonStyle.SUCCESS),
            ),
            when=F["sub_state"] == "ACTIVE",
        ),
        Row(
            Button(
                text=I18nFormat("btn-menu.renew"),
                id="renew",
                on_click=on_buy,
                when=~F["is_unlimited"] & ~F["storefront"],
            ),
            Button(
                text=I18nFormat("btn-menu.invite"),
                id="invite",
                on_click=on_invite,
                when=F["referral_enabled"],
            ),
            when=F["sub_state"] == "ACTIVE",
        ),
        # Expired
        Row(
            Button(
                text=I18nFormat("btn-menu.renew"),
                id="renew_expired",
                on_click=on_buy,
                style=Style(ButtonStyle.SUCCESS),
            ),
            when=(F["sub_state"] == "EXPIRED") & ~F["storefront"],
        ),
        Row(
            Button(text=Const("Посмотреть тарифы"), id="view_tariffs", on_click=on_buy),
            when=F["storefront"]
            & ((F["sub_state"] == "EXPIRED") | ((F["sub_state"] == "ACTIVE") & ~F["is_unlimited"])),
        ),
        Row(
            Start(
                text=I18nFormat("btn-subscription.promocode"),
                id="trial_promo",
                state=Subscription.PROMOCODE,
            ),
            when=~F["storefront"]
            & (
                (F["trial_available"] & F["trial_is_free"])
                | (F["is_trial"] & (F["sub_state"] == "ACTIVE"))
            ),
        ),
        Row(entry(False)),
        Row(
            WebApp(
                text=I18nFormat("btn-menu.web-cabinet"),
                url=Format("{web_cabinet_url}"),
            ),
            when=F["web_enabled"],
        ),
        Row(
            support_button,
            SwitchTo(
                text=Const(personalize("[[icon:info|ℹ️]] Информация")),
                id="service_info",
                state=MainMenu.INFORMATION,
                when=None if INFORMATION or TERMS or PRIVACY else F["has_app_alerts"],
            ),
        ),
        *custom_buttons,
        when=~F["admin_view"],
    ),
    Row(
        Button(
            text=I18nFormat("btn-admin.client-view-off"),
            id="client_view_off",
            on_click=on_client_view_off,
            style=Style(ButtonStyle.PRIMARY),
        ),
        when=F["client_mode"],
    ),
    # Admin summary screen
    Group(
        Row(
            Button(
                text=I18nFormat("btn-menu.stats"),
                id="overview",
                on_click=on_overview,
                style=Style(ButtonStyle.PRIMARY),
            ),
            when=F["owner_view"],
        ),
        Row(
            Start(
                text=I18nFormat("btn-admin.users"),
                id="admin_users",
                state=DashboardUsers.MAIN,
                when=require_permission(Permission.VIEW_USERS),
            ),
            SwitchTo(
                text=I18nFormat("btn-admin.payments"),
                id="admin_payments",
                state=MainMenu.ADMIN_PAYMENTS,
                when=require_permission(Permission.VIEW_STATISTICS),
            ),
        ),
        Row(
            Button(
                text=Const(personalize("[[icon:net|🌐]] Мониторинг")),
                id="open_monitor",
                on_click=on_monitor,
            ),
            when=F["owner_view"] & F["monitor_line"],
        ),
        Row(entry(True)),
        Row(
            SwitchTo(
                text=I18nFormat("btn-admin.catalog"),
                id="admin_catalog",
                state=MainMenu.ADMIN_CATALOG,
            ),
        ),
        Row(
            Start(
                text=I18nFormat("btn-admin.broadcast"),
                id="admin_broadcast",
                state=DashboardBroadcast.MAIN,
                when=require_permission(Permission.VIEW_BROADCAST),
            ),
            Start(
                text=I18nFormat("btn-admin.settings"),
                id="admin_settings",
                state=Dashboard.MAIN,
                mode=StartMode.RESET_STACK,
            ),
        ),
        Row(
            SwitchTo(text=I18nFormat("btn-admin.my-vpn"), id="my_vpn", state=MainMenu.MY_VPN),
        ),
        Row(
            Button(
                text=I18nFormat("btn-admin.client-view-on"),
                id="client_view_on",
                on_click=on_client_view_on,
            ),
        ),
        when=F["admin_view"],
    ),
    MessageInput(func=on_smart_search),
    IgnoreUpdate(),
    state=MainMenu.MAIN,
    getter=menu_getter,
)

download_links = (
    Row(
        Url(text=I18nFormat("btn-connect.ios"), id="dl_ios", url=Format("{url_ios}")),
        Url(text=I18nFormat("btn-connect.android"), id="dl_android", url=Format("{url_android}")),
    ),
    Row(
        Url(text=I18nFormat("btn-connect.windows"), id="dl_windows", url=Format("{url_windows}")),
        Url(
            text=I18nFormat("btn-connect.macos"),
            id="dl_universal",
            url=Format("{url_macos}"),
            when=~F["split_mac"],
        ),
        SwitchTo(
            text=I18nFormat("btn-connect.macos"),
            id="dl_mac",
            state=MainMenu.MAC,
            when=F["split_mac"],
        ),
    ),
)

mac = Window(
    Banner(BannerName.MENU, "mac"),
    I18nFormat("msg-menu-mac"),
    Row(
        Url(text=I18nFormat("btn-menu.apple"), id="dl_macos", url=Format("{url_macos}")),
        Url(
            text=I18nFormat("btn-menu.intel"), id="dl_macos_intel", url=Format("{url_macos_intel}")
        ),
    ),
    Row(SwitchTo(text=I18nFormat("btn-back.general"), id="back", state=MainMenu.DOWNLOAD)),
    IgnoreUpdate(),
    state=MainMenu.MAC,
    getter=connect_getter,
)

# Download only: works before buying and while the key is on its way.
download = Window(
    Banner(BannerName.MENU, "download"),
    I18nFormat("msg-menu-download"),
    *download_links,
    Row(
        SwitchTo(text=I18nFormat("btn-back.general"), id="back", state=MainMenu.MAIN),
    ),
    IgnoreUpdate(),
    state=MainMenu.DOWNLOAD,
    getter=connect_getter,
)

# Connect: needs the key. Downloading is one tap away for those without the app.
connect = Window(
    Banner(BannerName.MENU, "connect"),
    I18nFormat("msg-menu-connect"),
    Row(
        CopyText(
            text=I18nFormat("btn-connect.copy-key"),
            copy_text=Format("{sub_key}"),
        ),
        when=F["key_issued"],
    ),
    Row(
        Url(text=I18nFormat("btn-connect.guide"), id="guide", url=Format("{guide_url}")),
        when=F["guide_url"],
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-menu.download"),
            id="download",
            state=MainMenu.DOWNLOAD,
        ),
    ),
    Row(
        SwitchTo(text=I18nFormat("btn-back.general"), id="back", state=MainMenu.MAIN),
    ),
    IgnoreUpdate(),
    state=MainMenu.CONNECT,
    getter=connect_getter,
)

how_it_works = Window(
    Banner(BannerName.MENU, "guide", screen="connect"),
    I18nFormat("msg-menu-how-it-works"),
    Row(
        Button(
            text=I18nFormat("btn-menu.trial", value=F["free_trial_days"]),
            id="trial_free",
            on_click=on_get_trial,
            when=F["trial_available"] & F["trial_is_free"],
            style=Style(ButtonStyle.SUCCESS),
        ),
    ),
    Row(
        Button(
            text=I18nFormat("btn-menu.buy", when=~F["storefront"])
            + Const("Посмотреть тарифы", when=F["storefront"]),
            id="buy",
            on_click=on_buy,
        ),
    ),
    Row(
        SwitchTo(text=I18nFormat("btn-menu.download"), id="download", state=MainMenu.DOWNLOAD),
    ),
    Row(
        SwitchTo(text=I18nFormat("btn-back.general"), id="back", state=MainMenu.MAIN),
    ),
    IgnoreUpdate(),
    state=MainMenu.HOW_IT_WORKS,
    getter=menu_getter,
)

invite = Window(
    Banner(BannerName.REFERRAL, "invite"),
    I18nFormat("msg-menu-invite"),
    Row(
        CopyText(
            text=I18nFormat("btn-invite.copy"),
            copy_text=Format("{referral_url}"),
        ),
    ),
    Row(
        SwitchInlineQueryChosenChatButton(
            text=I18nFormat("btn-invite.send"),
            query=Format(INLINE_QUERY_INVITE),
            allow_user_chats=True,
            allow_group_chats=True,
            allow_channel_chats=True,
            id="send",
        ),
    ),
    Row(
        Button(
            text=I18nFormat("btn-invite.withdraw-points"),
            id="withdraw_points",
            on_click=on_withdraw_points,
            when=~F["has_points"],
        ),
        Url(
            text=I18nFormat("btn-invite.withdraw-points"),
            id="withdraw_points",
            url=Format("{withdraw}"),
            when=F["has_points"],
        ),
        when=F["is_points_reward"],
    ),
    Row(
        Button(
            text=I18nFormat("btn-invite.reset-referral"),
            id="reset_referral",
            on_click=on_reset_referral_code,
            when=F["referral_reset_enabled"],
        ),
    ),
    Row(
        SwitchTo(text=I18nFormat("btn-back.general"), id="back", state=MainMenu.MAIN),
    ),
    IgnoreUpdate(),
    state=MainMenu.INVITE,
    getter=invite_getter,
)

admin_back = Row(
    SwitchTo(text=I18nFormat("btn-admin.back-summary"), id="back_summary", state=MainMenu.MAIN),
)

overview = Window(
    Banner(BannerName.DASHBOARD, "statistics", screen="stats"),
    Format("{body}"),
    Row(
        *[
            Button(
                Const(name),
                id=f"period{i}",
                on_click=select_period,
                style=Style(ButtonStyle.PRIMARY, when=F["period"] == i),
            )
            for i, name in enumerate(PERIODS)
        ],
        when=F["period"] >= 0,
    ),
    admin_back,
    IgnoreUpdate(),
    state=MainMenu.OVERVIEW,
    getter=overview_getter,
)

admin_payments = Window(
    Banner(BannerName.MENU, "payments"),
    I18nFormat("msg-admin-payments"),
    Row(
        Button(
            text=I18nFormat("btn-dashboard.transactions"),
            id="transactions",
            on_click=on_transactions_list,
            when=require_permission(Permission.VIEW_STATISTICS),
        ),
    ),
    Row(
        Start(
            text=I18nFormat("btn-remnashop.gateways"),
            id="gateways",
            state=RemnashopGateways.MAIN,
            when=require_permission(Permission.VIEW_REMNASHOP),
        ),
    ),
    admin_back,
    IgnoreUpdate(),
    state=MainMenu.ADMIN_PAYMENTS,
)

admin_catalog = Window(
    Banner(BannerName.MENU, "catalog"),
    I18nFormat("msg-admin-catalog"),
    Row(
        Start(
            text=I18nFormat("btn-remnashop.plans"),
            id="plans",
            state=RemnashopPlans.MAIN,
            when=require_permission(Permission.VIEW_REMNASHOP),
        ),
        Start(
            text=I18nFormat("btn-dashboard.promocodes"),
            id="promocodes",
            state=DashboardPromocodes.MAIN,
            when=require_permission(Permission.VIEW_PROMOCODE),
        ),
    ),
    admin_back,
    IgnoreUpdate(),
    state=MainMenu.ADMIN_CATALOG,
)

# The admin's own subscription, as a client sees it, plus a free grant for themselves.
my_vpn = Window(
    Banner(BannerName.MENU, "my_vpn", screen="subscription"),
    I18nFormat("msg-admin-my-vpn"),
    Row(
        CopyText(text=I18nFormat("btn-connect.copy-key"), copy_text=Format("{sub_key}")),
        when=(F["sub_state"] == "ACTIVE") & F["key_issued"] & (F["sub_key"].len() <= 256),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-menu.download"),
            id="download",
            state=MainMenu.DOWNLOAD,
        ),
        when=F["sub_state"] == "ACTIVE",
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-admin.gift-self"),
            id="gift_self",
            state=MainMenu.GIFT_SELF,
            when=require_permission(Permission.USER_SUBSCRIPTION_EDITOR),
        ),
    ),
    admin_back,
    IgnoreUpdate(),
    state=MainMenu.MY_VPN,
    getter=menu_getter,
)

gift_self = Window(
    Banner(BannerName.MENU, "gift_self", screen="gift"),
    I18nFormat("msg-admin-gift-self"),
    Row(
        Button(text=I18nFormat("btn-admin.gift-month"), id="gift_30", on_click=on_gift_self),
        Button(text=I18nFormat("btn-admin.gift-year"), id="gift_365", on_click=on_gift_self),
    ),
    Row(
        Button(text=I18nFormat("btn-admin.gift-forever"), id="gift_0", on_click=on_gift_self),
    ),
    Row(SwitchTo(text=I18nFormat("btn-back.general"), id="back", state=MainMenu.MY_VPN)),
    IgnoreUpdate(),
    state=MainMenu.GIFT_SELF,
)

information = Window(
    Const(INFORMATION or "Информация"),
    Button(
        text=Format("{app_toggle}"),
        id="app_alerts",
        on_click=toggle_app_alerts,
        when=F["app_alerts"],
    ),
    *(
        [SwitchTo(text=Const("Условия и оферта"), id="terms", state=MainMenu.TERMS)]
        if TERMS
        else []
    ),
    *(
        [SwitchTo(text=Const("Конфиденциальность"), id="privacy", state=MainMenu.PRIVACY)]
        if PRIVACY
        else []
    ),
    SwitchTo(text=I18nFormat("btn-back.general"), id="info_back", state=MainMenu.MAIN),
    state=MainMenu.INFORMATION,
    getter=alert_getter,
)

privacy = Window(
    Const(PRIVACY or "Политика не опубликована"),
    SwitchTo(text=I18nFormat("btn-back.general"), id="privacy_back", state=MainMenu.INFORMATION),
    state=MainMenu.PRIVACY,
)

terms = Window(
    Const(TERMS or "Условия не опубликованы"),
    SwitchTo(text=I18nFormat("btn-back.general"), id="terms_back", state=MainMenu.INFORMATION),
    state=MainMenu.TERMS,
)

router = Dialog(
    menu,
    catalogue_window,
    order_window,
    information,
    terms,
    privacy,
    connect,
    download,
    mac,
    how_it_works,
    invite,
    overview,
    admin_payments,
    admin_catalog,
    my_vpn,
    gift_self,
)
