from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from adaptix import Retort

from src.application.dto import PlanSnapshotDto, SubscriptionDto
from src.application.dto.settings import SettingsDto
from src.core import branding
from src.core.config import AppConfig
from src.core.constants import CONTAINER_KEY, GOTO_PREFIX, PAYMENT_PREFIX, USER_KEY
from src.core.enums import (
    Currency,
    Locale,
    PurchaseType,
    ReferralRewardStrategy,
    Role,
    SubscriptionStatus,
)
from src.core.utils.time import datetime_now
from src.infrastructure.di.providers.i18n import I18nProvider
from src.infrastructure.dobby.links import is_key_issued
from src.infrastructure.dobby.reminders import EXPIRED, ReminderRow, build_event
from src.telegram.keyboards import get_buy_keyboard, get_renew_keyboard
from src.telegram.routers.extra.goto import on_goto
from src.telegram.routers.menu.dialog import invite as invite_window
from src.telegram.routers.menu.dialog import menu
from src.telegram.routers.menu.getters import (
    SubState,
    referral_reward_days,
    subscription_screen_data,
)
from src.telegram.routers.subscription import handlers
from src.telegram.routers.subscription.handlers import PURCHASE_TYPE_KEY
from src.telegram.states import MainMenu, Subscription

KEY = "https://sub.example.com/abc"
PLACEHOLDER = "https://sub.example.invalid/abc"


@pytest.fixture(scope="module")
def i18n() -> Any:
    hub = I18nProvider().get_translator_hub(AppConfig.get(), Retort())
    return hub.get_translator_by_locale(Locale.RU)


def sub(
    days: float = 10,
    status: SubscriptionStatus = SubscriptionStatus.ACTIVE,
    is_trial: bool = False,
    url: str = KEY,
) -> SubscriptionDto:
    return SubscriptionDto(
        user_remna_id=uuid4(),
        status=status,
        is_trial=is_trial,
        traffic_limit=0,
        device_limit=0,
        traffic_limit_strategy=PlanSnapshotDto.test().traffic_limit_strategy,
        expire_at=datetime_now() + timedelta(days=days),
        url=url,
        plan_snapshot=PlanSnapshotDto.test(),
    )


# Key placeholder


@pytest.mark.parametrize(
    ("url", "issued"),
    [
        (KEY, True),
        (PLACEHOLDER, False),
        ("https://invalid/abc", False),
        ("", False),
        (None, False),
        ("   ", False),
    ],
)
def test_key_issued(url: Optional[str], issued: bool) -> None:
    assert is_key_issued(url) is issued


# Main screen state


def test_active_subscription() -> None:
    data = subscription_screen_data(sub(days=9.5), key_is_live=True)
    assert data["sub_state"] == SubState.ACTIVE
    assert data["days_left"] == 10
    assert data["purchase_type"] == PurchaseType.RENEW
    assert data["key_issued"] is True


def test_expired_subscription() -> None:
    data = subscription_screen_data(sub(days=-1))
    assert data["sub_state"] == SubState.EXPIRED
    assert data["days_left"] == 0


def test_paused_subscription() -> None:
    data = subscription_screen_data(sub(status=SubscriptionStatus.DISABLED))
    assert data["sub_state"] == SubState.PAUSED


def test_trial_renew_buys_a_plan() -> None:
    assert subscription_screen_data(sub(is_trial=True))["purchase_type"] == PurchaseType.NEW


# Texts


def main_menu(i18n: Any, **kwargs: Any) -> str:
    base = {
        "sub_state": "NONE",
        "storefront": 0,
        "free_trial_days": 0,
        "is_unlimited": 0,
        "expire_date": "01.12.2026",
        "days_left": 5,
        "sub_key": KEY,
        "key_issued": 1,
    }
    return str(i18n.get("msg-main-menu", **{**base, **kwargs}))


def test_main_menu_without_subscription(i18n: Any) -> None:
    assert "Оформите подписку" not in main_menu(i18n, storefront=1)
    with_trial = main_menu(i18n, free_trial_days=3)
    without_trial = main_menu(i18n)
    assert "Оформите подписку и получите ключ" in without_trial
    assert with_trial == without_trial + "\n\n🎁 Первые 3 дня бесплатно, без привязки карты."
    assert "3 дня" not in main_menu(i18n, free_trial_days=7)
    assert "бесплатно" not in without_trial


def test_main_menu_active_shows_date_days_and_key(i18n: Any) -> None:
    text = main_menu(i18n, sub_state="ACTIVE", days_left=5)
    assert "Активна до 01.12.2026" in text
    assert "осталось 5 дней" in text
    assert f"<code>{KEY}</code>" in text
    assert "осталось 1 день" in main_menu(i18n, sub_state="ACTIVE", days_left=1)
    assert "осталось 3 дня" in main_menu(i18n, sub_state="ACTIVE", days_left=3)


def test_main_menu_active_without_key(i18n: Any) -> None:
    text = main_menu(i18n, sub_state="ACTIVE", key_issued=0, sub_key=PLACEHOLDER)
    assert "Ключ появится" in text
    assert PLACEHOLDER not in text


def test_main_menu_expired_and_paused(i18n: Any) -> None:
    assert "закончилась 01.12.2026" in main_menu(i18n, sub_state="EXPIRED")
    assert "приостановлена" in main_menu(i18n, sub_state="PAUSED")


@pytest.mark.parametrize("state", ["NONE", "ACTIVE", "EXPIRED", "PAUSED"])
def test_no_traffic_or_devices_on_the_main_screen(i18n: Any, state: str) -> None:
    text = main_menu(i18n, sub_state=state).lower()
    assert "трафик" not in text
    assert "устройств" not in text.replace("на все устройства", "")


def test_connect_and_download_screens(i18n: Any) -> None:
    connect = str(i18n.get("msg-menu-connect"))
    assert "само выбирает подключение" in str(i18n.get("msg-menu-how-it-works"))
    assert "Скопировать ключ" in connect
    assert "Скачать" in connect and "Auto connect" in connect  # for those without the app
    assert "подписка нужна" in str(i18n.get("msg-menu-download"))


def test_waiting_for_the_key_suggests_downloading(i18n: Any) -> None:
    text = main_menu(i18n, sub_state="ACTIVE", key_issued=0, sub_key=PLACEHOLDER)
    assert "скачать приложение" in text


def test_copy_buttons_have_no_own_icon(i18n: Any) -> None:
    # Telegram draws its own icon on copy buttons.
    for key in ("btn-invite.copy", "btn-connect.copy-key"):
        assert str(i18n.get(key))[0].isalpha()


def test_payment_screen(i18n: Any) -> None:
    text = str(
        i18n.get(
            "msg-subscription-confirm",
            period="3 месяца",
            final_amount=499,
            currency="₽",
            discount_percent=0,
            original_amount=499,
            is_free=0,
            client_view_blocked=0,
        )
    )
    assert "3 месяца" in text and "499" in text
    assert "включится сама" in text
    assert "499 ₽" in str(i18n.get("btn-subscription.pay", final_amount=499, currency="₽"))


# Reminder -> choosing a term


class FakeBg:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    def bg(self, **kwargs: Any) -> "FakeBg":
        return self

    async def start(self, **kwargs: Any) -> None:
        self.started.append(kwargs)


class FakeCallback:
    def __init__(self, data: str) -> None:
        self.data = data

    async def answer(self) -> None:
        return None


@pytest.mark.parametrize("purchase_type", [PurchaseType.RENEW, PurchaseType.NEW])
async def test_reminder_button_opens_choosing_a_term(purchase_type: PurchaseType) -> None:
    manager = FakeBg()
    user = SimpleNamespace(telegram_id=1, log="[test]")
    callback = FakeCallback(f"{GOTO_PREFIX}{PAYMENT_PREFIX}{purchase_type}")

    await on_goto(callback, manager, user)  # type: ignore[arg-type]

    (started,) = manager.started
    assert started["state"] == Subscription.MAIN
    assert started["data"] == {PURCHASE_TYPE_KEY: purchase_type}


class FakeStartManager:
    def __init__(self, state: object) -> None:
        self.state = state
        self.middleware_data: dict[str, Any] = {}

    def current_context(self) -> Any:
        return SimpleNamespace(state=self.state)


async def test_success_screen_after_payment_does_not_restart_the_purchase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[Any] = []

    async def fake_begin(manager: Any, purchase_type: PurchaseType) -> None:
        started.append(purchase_type)

    monkeypatch.setattr(handlers, "_begin_purchase_from_container", fake_begin)

    # What the payment redirect passes when it opens the success screen.
    success = FakeStartManager(Subscription.SUCCESS)
    await handlers.on_subscription_start({"purchase_type": PurchaseType.NEW}, success)  # type: ignore[arg-type]
    assert started == []

    # "Buy" / "Renew" / reminder buttons.
    main = FakeStartManager(Subscription.MAIN)
    await handlers.on_subscription_start({PURCHASE_TYPE_KEY: PurchaseType.RENEW}, main)  # type: ignore[arg-type]
    assert started == [PurchaseType.RENEW]


def test_defaults_sell_in_roubles() -> None:
    assert SettingsDto().default_currency == Currency.RUB


def test_expiry_notices(i18n: Any) -> None:
    expired = str(i18n.get("event-subscription.expired", is_trial=0, expire_date="26.11.2026"))
    assert expired.startswith("<b>⌛ Подписка закончилась</b>")
    assert "Ключ останется прежним." in expired
    trial = str(i18n.get("event-subscription.expired", is_trial=1, expire_date="26.11.2026"))
    assert trial == (
        "<b>⌛ Пробный период закончился</b>\n\nОформите подписку, чтобы возобновить доступ."
    )
    for days, heading in [(1, "Остался 1 день"), (2, "Осталось 2 дня"), (3, "Осталось 3 дня")]:
        for is_trial in (0, 1):
            text = str(
                i18n.get(
                    "event-subscription.expiring",
                    is_trial=is_trial,
                    value=days,
                    expire_date="26.11.2026",
                )
            )
            period = "пробного периода" if is_trial else "подписки"
            body = (
                "📅 Бесплатный доступ активен до 26.11.2026.\n\nНе забудьте оформить подписку!"
                if is_trial
                else (
                    "📅 Доступ активен до 26.11.2026.\n\n"
                    "Не забудьте продлить! Ключ останется прежним."
                )
            )
            assert text == f"<b>⏳ {heading} {period}</b>\n\n{body}"


def test_followup_after_expiry(i18n: Any) -> None:
    for is_trial in (0, 1):
        for days, elapsed in [(1, "1 день"), (3, "3 дня"), (7, "7 дней")]:
            text = str(i18n.get("event-subscription.expired-ago", is_trial=is_trial, value=days))
            assert f"{elapsed} назад" in text
            assert text.lower().count("подписк") == 1
            assert ("Ключ останется прежним." in text) == (not is_trial)


def test_choosing_a_term_does_not_repeat_the_buttons(i18n: Any) -> None:
    text = str(i18n.get("msg-subscription-duration", plan="1 месяц", description=0))
    assert "1 месяц" not in text


def invite(i18n: Any, **kwargs: Any) -> str:
    base = {"reward_type": "EXTRA_DAYS", "reward_days": 30, "friend_days": 30}
    base |= {"referrals": 2, "payments": 1, "points": 0}
    return str(i18n.get("msg-menu-invite", **{**base, **kwargs}))


def test_invite_names_the_days_for_both(i18n: Any) -> None:
    text = invite(i18n)
    assert "вы получите <b>+30 дней</b>" in text
    assert "а он — <b>+30 дней</b>" in text


def test_invite_without_friend_bonus(i18n: Any) -> None:
    text = invite(i18n, reward_days=1, friend_days=0)
    assert "<b>+1 день</b>" in text
    assert ", а он —" not in text


def test_invite_when_reward_is_not_fixed_days(i18n: Any) -> None:
    assert "бесплатные дни" in invite(i18n, reward_days=0)
    assert "баллы" in invite(i18n, reward_days=0, reward_type="POINTS")


def test_reward_days_only_for_fixed_extra_days() -> None:
    referral = SettingsDto().referral
    assert referral_reward_days(referral) == 30
    referral.reward.strategy = ReferralRewardStrategy.PERCENT
    assert referral_reward_days(referral) == 0


def test_payment_screen_says_no_auto_renewal(i18n: Any) -> None:
    text = str(
        i18n.get(
            "msg-subscription-confirm",
            period="1 месяц",
            final_amount=199,
            currency="₽",
            discount_percent=0,
            original_amount=199,
            is_free=0,
            client_view_blocked=0,
        )
    )
    assert "без автопродления" in text


@pytest.mark.parametrize("keyboard", [get_renew_keyboard, get_buy_keyboard])
def test_notice_buttons_include_the_main_menu(keyboard: Any) -> None:
    rows = keyboard().inline_keyboard
    assert rows[-1][0].text == "btn-back.menu"
    assert rows[-1][0].callback_data == f"{GOTO_PREFIX}{MainMenu.MAIN.state}"


def test_reminders_carry_the_expiry_date() -> None:
    expire_at = datetime_now().replace(year=2026, month=11, day=26)
    row = ReminderRow(1, uuid4(), expire_at, False)
    user = SimpleNamespace(id=1)
    assert build_event(EXPIRED, row, user).expire_date == "26.11.2026"  # type: ignore[attr-defined]
    assert build_event("before_72h", row, user).expire_date == "26.11.2026"  # type: ignore[attr-defined]


async def test_phone_keyboard_rows_and_action_icons(
    i18n: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = Mock(
        middleware_data={
            USER_KEY: SimpleNamespace(role=Role.OWNER),
            CONTAINER_KEY: Mock(get=AsyncMock(return_value=i18n)),
        }
    )
    for name in ("renew", "buy"):
        monkeypatch.setitem(branding.BUTTONS, "btn-menu." + name, name)
        monkeypatch.setitem(branding.ICONS, name, "123456")
    data: dict[str, Any] = {
        "admin_view": False,
        "client_mode": False,
        "owner_view": True,
        "sub_state": "ACTIVE",
        "key_issued": True,
        "sub_key": KEY,
        "is_unlimited": False,
        "referral_enabled": True,
        "web_enabled": False,
        "storefront": False,
        "support_url": KEY,
        "row_1_buttons": [],
        "row_2_buttons": [],
        "row_3_buttons": [],
        "referral_url": KEY,
        "referral_reset_enabled": True,
        "is_points_reward": False,
        "trial_available": False,
        "trial_is_free": False,
    }
    for state, action in (("ACTIVE", "renew"), ("EXPIRED", "renew_expired"), ("NONE", "buy")):
        data.update(sub_state=state, storefront=False)
        rows = await menu.keyboard.render_keyboard(data, manager)
        buttons = [b for row in rows for b in row]
        button = next(b for b in buttons if b.callback_data == action)
        assert button.icon_custom_emoji_id == "123456"
        assert "🔄" not in button.text
        assert sum(b.url == KEY for b in buttons) == 1
        data.update(storefront=True)
        rows = await menu.keyboard.render_keyboard(data, manager)
        assert [b.text for row in rows for b in row].count("Посмотреть тарифы") == 1
        assert all(b.callback_data != action for row in rows for b in row)

    data.update(admin_view=True, storefront=False)
    rows = await menu.keyboard.render_keyboard(data, manager)
    for action in ("admin_catalog", "client_view_on"):
        assert any(len(row) == 1 and row[0].callback_data == action for row in rows)
    rows = await invite_window.keyboard.render_keyboard(data, manager)
    assert len(rows[0]) == 1 and rows[0][0].copy_text.text == KEY
    assert len(rows[1]) == 1 and rows[1][0].switch_inline_query_chosen_chat
