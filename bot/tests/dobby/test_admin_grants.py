from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from adaptix import Retort

from src.core.config import AppConfig
from src.core.constants import GOTO_PREFIX, USER_KEY
from src.core.enums import Locale
from src.infrastructure.di.providers.i18n import I18nProvider
from src.telegram.routers.dashboard.users.user import handlers
from src.telegram.states import MainMenu


@pytest.fixture(scope="module")
def i18n():
    hub = I18nProvider().get_translator_hub(AppConfig.get(), Retort())
    return hub.get_translator_by_locale(Locale.RU)


@pytest.fixture
def grant():
    actor = SimpleNamespace(id=1)
    target = SimpleNamespace(id=2, telegram_id=22, is_blocked=False, is_bot_blocked=False)
    sub = SimpleNamespace(
        is_active=True, is_unlimited=False, expire_at=datetime(2027, 3, 22, tzinfo=UTC)
    )
    dm = SimpleNamespace(
        middleware_data={USER_KEY: actor},
        dialog_data={handlers.TARGET_USER_ID: 2, "selected_plan_id": 1},
        switch_to=AsyncMock(),
    )
    return dm, AsyncMock(return_value=(target, sub)), AsyncMock()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,days,phrase",
    [
        ("grant", 90, "90 дней"),
        ("input", 21, "21 день"),
        ("select", 22, "22 дня"),
        ("select", 11, "11 дней"),
        ("grant", -1, "бессрочный доступ"),
    ],
)
async def test_manual_access(grant, i18n, kind, days, phrase):
    dm, action, notifier = grant
    target, sub = action.return_value
    sub.is_unlimited = days == -1
    if kind == "grant":
        await handlers.on_subscription_duration_select.__dishka_orig_func__(
            None, None, dm, days, notifier, action
        )
    elif kind == "input":
        await handlers.on_duration_input.__dishka_orig_func__(
            SimpleNamespace(text=str(days)), None, dm, notifier, action
        )
    else:
        await handlers.on_duration_select.__dishka_orig_func__(
            None, None, dm, days, notifier, action
        )
    action.assert_awaited_once()
    notifier.notify_user.assert_awaited_once()
    args = notifier.notify_user.await_args
    assert args.args == (target,)
    payload = args.kwargs["payload"]
    text = i18n.get(payload.i18n_key, **payload.i18n_kwargs)
    assert ("Подписка активирована" if kind == "grant" else "Подписка продлена") in text
    assert phrase in text
    assert ("22 марта 2027 года" in text) == (days > 0)
    assert not any(word in text.lower() for word in ("подар", "оплат", "бесплат", "http"))
    assert payload.delete_after is None
    [[button]] = payload.reply_markup.inline_keyboard
    assert "Моя подписка" in i18n.get(button.text)
    assert button.callback_data == f"{GOTO_PREFIX}{MainMenu.MAIN.state}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["blocked", "bot_blocked", "inactive", "self", "no_chat", "zero", "subtract"]
)
async def test_no_grant_notice(grant, case):
    dm, action, notifier = grant
    target, sub = action.return_value
    target.is_blocked = case == "blocked"
    target.is_bot_blocked = case == "bot_blocked"
    target.telegram_id = None if case == "no_chat" else 22
    target.id = 1 if case == "self" else 2
    sub.is_active = case != "inactive"
    days = {"zero": 0, "subtract": -1}.get(case, 30)
    await handlers.on_duration_select.__dishka_orig_func__(None, None, dm, days, notifier, action)
    notifier.notify_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_grant(grant):
    dm, action, notifier = grant
    action.side_effect = ValueError
    with pytest.raises(ValueError):
        await handlers.on_subscription_duration_select.__dishka_orig_func__(
            None, None, dm, 30, notifier, action
        )
    notifier.notify_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_delivery_does_not_repeat_grant(grant):
    dm, action, notifier = grant
    notifier.notify_user.side_effect = RuntimeError
    await handlers.on_subscription_duration_select.__dishka_orig_func__(
        None, None, dm, 30, notifier, action
    )
    action.assert_awaited_once()
    dm.switch_to.assert_awaited_once()
