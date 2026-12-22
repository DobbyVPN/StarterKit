import math
import os
from enum import StrEnum
from typing import Any

from aiogram import Bot
from aiogram_dialog import DialogManager
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from loguru import logger
from redis.asyncio import Redis

from src.application.common import BotService, Remnawave, TranslatorRunner
from src.application.common.dao import ReferralDao, SettingsDao, SubscriptionDao
from src.application.common.policy import Permission, PermissionPolicy
from src.application.dto import SubscriptionDto, TelegramUserDto
from src.application.dto.settings import ReferralSettingsDto
from src.application.use_cases.misc.queries.menu import GetMenuData
from src.core.branding import personalize
from src.core.config import AppConfig
from src.core.enums import (
    PurchaseType,
    ReferralLevel,
    ReferralRewardStrategy,
    ReferralRewardType,
    Role,
    SubscriptionStatus,
)
from src.core.exceptions import MenuRenderError
from src.core.utils.time import datetime_now
from src.infrastructure.dobby.admin import AdminSummaryService, ClientViewStore, format_amounts
from src.infrastructure.dobby.config import DobbyConfig
from src.infrastructure.dobby.downloads import AndroidDownloadLink
from src.infrastructure.dobby.links import is_key_issued
from src.infrastructure.dobby.live_links import LiveLinkStore, key_ready
from src.infrastructure.dobby.releases import APP
from src.telegram.service_status import monitor_status


@inject
async def menu_getter(
    dialog_manager: DialogManager,
    config: AppConfig,
    user: TelegramUserDto,
    bot_service: FromDishka[BotService],
    i18n: FromDishka[TranslatorRunner],
    get_menu_data: FromDishka[GetMenuData],
    settings_dao: FromDishka[SettingsDao],
    client_view: FromDishka[ClientViewStore],
    admin_summary: FromDishka[AdminSummaryService],
    bot: Bot,
    redis: FromDishka[Redis],
    live_links: FromDishka[LiveLinkStore],
    dobby: FromDishka[DobbyConfig],
    **kwargs: Any,
) -> dict[str, Any]:
    try:
        menu_data = await get_menu_data(user)
        settings = await settings_dao.get()
        support_url = bot_service.get_support_url(text=i18n.get("message.help"))

        purchase_discount = user.purchase_discount or 0
        personal_discount = user.personal_discount or 0
        show_purchase_discount = purchase_discount > 0 and purchase_discount >= personal_discount
        show_personal_discount = personal_discount > 0 and not show_purchase_discount

        data: dict[str, Any] = {
            # user
            "telegram_id": user.telegram_id,
            "storefront": settings.access.storefront,
            "email": user.email,
            "name": user.name,
            "personal_discount": personal_discount,
            "show_personal_discount": show_personal_discount,
            "purchase_discount": purchase_discount,
            "show_purchase_discount": show_purchase_discount,
            "has_app_alerts": user.role == Role.USER and dobby.releases_repository == APP,
            # ui / config
            "is_mini_app": config.bot.is_mini_app,
            "is_mini_app_reserve": config.bot.is_mini_app and settings.extra.mini_app_reserve,
            "support_url": support_url,
            "web_enabled": config.web_enabled,
            "web_cabinet_url": config.web_cabinet_url.strip(),
            # referral
            "referral_enabled": menu_data.is_referral_enabled,
            # defaults
            "sub_state": SubState.NONE,
            "purchase_type": PurchaseType.NEW,
            "key_issued": False,
            "has_subscription": False,
            "connectable": False,
            "trial_available": False,
            "trial_is_free": True,
            "trial_price": "",
            "free_trial_days": 0,
            "has_device_limit": False,
            "is_trial": False,
            # subscription-related (nullable)
            "status": None,
            "subscription_type": None,
            "traffic_limit": None,
            "device_limit": None,
            "expire_time": None,
            "reset_time": None,
            "connection_url": None,
            "subscription_url": None,
            "row_1_buttons": [b for b in menu_data.custom_buttons if b.index in (1, 2)],
            "row_2_buttons": [b for b in menu_data.custom_buttons if b.index in (3, 4)],
            "row_3_buttons": [b for b in menu_data.custom_buttons if b.index in (5, 6)],
        }
        data.update(await admin_screen_data(user, client_view, admin_summary, dialog_manager))

        data["monitor_line"] = ""
        if data["admin_view"] and os.getenv("DOBBY_MONITOR_ENABLED") == "1":
            report = await monitor_status(redis, bot.id, config.bot.owner_id)
            data["monitor_line"] = (
                personalize("[[icon:net|🌐]] Мониторинг — ") + report.partition("\n")[0]
            )

        if not menu_data.current_subscription:
            logger.debug(f"{user.log} has no active subscription")
            trial_plan = None if settings.access.storefront else menu_data.available_trial
            trial_is_free = True
            trial_price_str = ""
            if trial_plan and menu_data.is_trial_available:
                currency = settings.default_currency
                raw_price = trial_plan.durations[0].get_price(currency)
                trial_is_free = raw_price == 0
                trial_price_str = (
                    f"{raw_price.normalize():f} {currency.symbol}" if not trial_is_free else ""
                )
                if trial_is_free:
                    data["free_trial_days"] = trial_plan.durations[0].days
            data["trial_available"] = bool(menu_data.is_trial_available and trial_plan)
            data["trial_is_free"] = trial_is_free
            data["trial_price"] = trial_price_str
            return data

        subscription = menu_data.current_subscription
        live = await key_ready(subscription.url, live_links)
        data.update(subscription_screen_data(subscription, key_is_live=live))
        logger.debug(f"Menu data for user {user.log}: {data}")
        return data

    except Exception as e:
        raise MenuRenderError(str(e)) from e


def referral_reward_days(referral: ReferralSettingsDto) -> int:
    """Days the inviter gets per paying friend, if the reward is a fixed number of days."""
    reward = referral.reward
    if (
        reward.type != ReferralRewardType.EXTRA_DAYS
        or reward.strategy != ReferralRewardStrategy.AMOUNT
    ):
        return 0
    return max(reward.config.get(ReferralLevel.FIRST, 0), 0)


async def admin_screen_data(
    user: TelegramUserDto,
    client_view: ClientViewStore,
    admin_summary: AdminSummaryService,
    dialog_manager: DialogManager,
) -> dict[str, Any]:
    """Admins see the summary instead of the client screen, unless they view as a client."""
    is_admin = PermissionPolicy.has_permission(user, Permission.VIEW_DASHBOARD)
    client_mode = is_admin and await client_view.is_on(user.id)
    data: dict[str, Any] = {
        "is_admin": is_admin,
        "client_mode": client_mode,
        "admin_view": is_admin and not client_mode,
        "owner_view": user.is_owner and not client_mode,
        # Always present: hidden texts are still formatted, so their values must exist.
        "active_subscriptions": 0,
        "revenue_today": "",
        "revenue_month": "",
    }
    if data["admin_view"]:
        summary = await admin_summary.get(datetime_now())
        data.update(
            {
                "active_subscriptions": summary.active,
                "revenue_today": format_amounts(summary.revenue_today),
                "revenue_month": format_amounts(summary.revenue_month),
            }
        )
    return data


class SubState(StrEnum):
    NONE = "NONE"
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    PAUSED = "PAUSED"


def subscription_screen_data(
    subscription: SubscriptionDto, key_is_live: bool = False
) -> dict[str, Any]:
    """What the main screen shows for a current subscription: state, date, key."""
    status = subscription.current_status
    if status == SubscriptionStatus.DISABLED:
        state = SubState.PAUSED
    elif status == SubscriptionStatus.EXPIRED:
        state = SubState.EXPIRED
    else:
        state = SubState.ACTIVE

    left = subscription.expire_at - datetime_now()
    days_left = max(0, math.ceil(left.total_seconds() / 86400))
    return {
        "has_subscription": True,
        "sub_state": state,
        "is_trial": subscription.is_trial,
        "is_unlimited": subscription.is_unlimited,
        "expire_date": subscription.expire_at.strftime("%d.%m.%Y"),
        "days_left": days_left,
        "term_days": subscription.plan_snapshot.duration,
        # A trial cannot be renewed: "Renew" buys a plan instead.
        "purchase_type": PurchaseType.NEW if subscription.is_trial else PurchaseType.RENEW,
        "sub_key": subscription.url,
        "key_issued": key_is_live and is_key_issued(subscription.url),
        "status": status,
        "connectable": state == SubState.ACTIVE,
        "subscription_url": subscription.url,
    }


def get_platform_icon(i18n: TranslatorRunner, platform: str | None) -> str:
    known_platforms = {"ios", "android", "windows", "macos", "linux"}

    if platform and platform.lower() in known_platforms:
        return i18n.get(f"platform-icon.{platform.lower()}")
    return i18n.get("platform-icon.default")


@inject
async def devices_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    i18n: FromDishka[TranslatorRunner],
    subscription_dao: FromDishka[SubscriptionDao],
    remnawave: FromDishka[Remnawave],
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    current_subscription = await subscription_dao.get_current(user.id)

    if not current_subscription:
        raise ValueError(f"Current subscription for user '{user.telegram_id}' not found")

    devices = await remnawave.get_devices(current_subscription.user_remna_id)

    formatted_devices = [
        {
            "index": index,
            "hwid": device.hwid,
            "platform": device.platform or False,
            "device_model": device.device_model or False,
            "user_agent": device.user_agent,
            "platform_icon": get_platform_icon(i18n, device.platform),
            "created_at": device.created_at.strftime("%d.%m.%Y"),
            "label": i18n.get(
                "btn-devices.item",
                platform_icon=get_platform_icon(i18n, device.platform),
                platform=device.platform or False,
                device_model=device.device_model or False,
                created_at=device.created_at.strftime("%d.%m.%Y"),
            ),
        }
        for index, device in enumerate(devices)
    ]

    dialog_manager.dialog_data["hwid_map"] = formatted_devices

    settings = await settings_dao.get()

    return {
        "current_count": len(devices),
        "max_count": current_subscription.device_limit,
        "devices": formatted_devices,
        "devices_empty": len(devices) == 0,
        "has_devices": len(devices) > 0,
        "device_single_enabled": int(settings.extra.device_single_reset.enabled),
        "device_all_enabled": int(settings.extra.device_all_reset.enabled),
        "link_reset_enabled": int(settings.extra.link_reset.enabled),
    }


@inject
async def device_confirm_delete_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    **kwargs: Any,
) -> dict[str, Any]:
    return {
        "device_model": dialog_manager.dialog_data.get("selected_device_model", ""),
        "platform": dialog_manager.dialog_data.get("selected_platform", ""),
        "platform_icon": dialog_manager.dialog_data.get("selected_platform_icon", ""),
        "created_at": dialog_manager.dialog_data.get("selected_created_at", ""),
    }


@inject
async def invite_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    bot_service: FromDishka[BotService],
    i18n: FromDishka[TranslatorRunner],
    settings_dao: FromDishka[SettingsDao],
    referral_dao: FromDishka[ReferralDao],
    dobby_config: FromDishka[DobbyConfig],
    **kwargs: Any,
) -> dict[str, Any]:
    settings = await settings_dao.get()
    referrals = await referral_dao.get_referrals_count(user.id)
    payments = await referral_dao.get_referrals_with_payment_count(user.id)
    referral_url = await bot_service.get_referral_url(user.referral_code)
    support_url = bot_service.get_support_url(text=i18n.get("message.withdraw-points"))

    return {
        "reward_type": settings.referral.reward.type,
        "referrals": referrals,
        "payments": payments,
        "points": user.points,
        "is_points_reward": settings.referral.reward.is_points,
        "has_points": True if user.points > 0 else False,
        "referral_url": referral_url,
        "withdraw": support_url,
        "referral_reset_enabled": int(settings.extra.referral_reset.enabled),
        # Concrete days for the invite text; 0 when the reward is not a fixed number of days.
        "reward_days": referral_reward_days(settings.referral),
        "friend_days": max(dobby_config.referral_friend_bonus_days, 0),
    }


@inject
async def invite_about_getter(
    dialog_manager: DialogManager,
    i18n: FromDishka[TranslatorRunner],
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    settings = await settings_dao.get()
    reward_config = settings.referral.reward.config

    max_level = settings.referral.level.value
    identical_reward = settings.referral.reward.is_identical

    reward_levels: dict[str, str] = {}
    for lvl, val in reward_config.items():
        if lvl.value <= max_level:
            reward_levels[f"reward_level_{lvl.value}"] = i18n.get(
                "msg-invite-reward",
                value=val,
                reward_strategy_type=settings.referral.reward.strategy,
                reward_type=settings.referral.reward.type,
            )

    return {
        **reward_levels,
        "reward_type": settings.referral.reward.type,
        "reward_strategy_type": settings.referral.reward.strategy,
        "accrual_strategy": settings.referral.accrual_strategy,
        "identical_reward": identical_reward,
        "max_level": max_level,
    }


@inject
async def connect_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    subscription_dao: FromDishka[SubscriptionDao],
    dobby_config: FromDishka[DobbyConfig],
    android_link: FromDishka[AndroidDownloadLink],
    live_links: FromDishka[LiveLinkStore],
    **kwargs: Any,
) -> dict[str, Any]:
    """ "Connect DobbyVPN": download links and the key, or a note that the key is on its way."""
    subscription = await subscription_dao.get_current(user.id)
    key = subscription.url if subscription else ""
    return {
        "sub_key": key,
        "key_issued": await key_ready(key, live_links),
        "url_ios": dobby_config.download_url_ios,
        "url_android": await android_link.get(),
        "url_windows": dobby_config.download_url_windows,
        "split_mac": bool(
            dobby_config.download_url_macos_intel
            and dobby_config.download_url_macos_intel != dobby_config.download_url_macos
        ),
        "url_macos": dobby_config.download_url_macos,
        "url_macos_intel": dobby_config.download_url_macos_intel,
        "guide_url": dobby_config.connect_guide_url,
    }
