import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from src.application.dto.settings import AccessSettingsDto
from src.core import branding
from src.core.enums import AccessMode, Role
from src.infrastructure.services.command import CommandService
from src.monitoring.observer import Plan
from src.monitoring.route import fingerprint
from src.monitoring.status import snapshot
from src.telegram import service_status
from src.telegram.routers.extra import owner


async def test_scope(monkeypatch):
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "1")
    monkeypatch.setattr(owner.ledger, "enabled", lambda: False)
    bot = AsyncMock()
    config = SimpleNamespace(
        bot=SimpleNamespace(setup_commands=True, owner_id=10), locales=[], default_locale="ru"
    )
    hub = Mock()
    hub.get_translator_by_locale.return_value.get.return_value = "description"
    await CommandService(bot, config, hub).setup_commands()
    common, private = [c.kwargs for c in bot.set_my_commands.await_args_list]
    assert private["scope"].chat_id == 10
    assert [c.command for c in private["commands"][:3]] == ["status", "monitor", "access"]
    assert private["commands"][3:] == common["commands"]
    assert not {"receipts", "monitor", "access", "status"} & {c.command for c in common["commands"]}


async def test_private_summary(monkeypatch):
    monkeypatch.delenv("DOBBY_MONITOR_ENABLED", raising=False)
    monkeypatch.setattr(owner.ledger, "enabled", lambda: False)
    message = SimpleNamespace(
        chat=SimpleNamespace(id=10, type="private"),
        from_user=SimpleNamespace(id=10),
        answer=AsyncMock(),
    )
    user = SimpleNamespace(role=Role.OWNER, telegram_id=10)
    assert not owner.private_owner(message, 11, user, 10)
    assert not owner.private_owner(message, 10, SimpleNamespace(role=None, telegram_id=10), 10)
    summary = SimpleNamespace(
        get=AsyncMock(return_value=SimpleNamespace(active=5, revenue_today={}, sales_today=0))
    )
    settings = SimpleNamespace(
        get=AsyncMock(
            return_value=SimpleNamespace(
                access=AccessSettingsDto(
                    storefront=True, payments_allowed=True, registration_allowed=True
                )
            )
        )
    )
    args = (
        message,
        SimpleNamespace(command="status"),
        user,
        SimpleNamespace(bot=SimpleNamespace(owner_id=10)),
        AsyncMock(),
        None,
        None,
        summary,
        settings,
    )
    message.chat.type = "group"
    await owner.shortcut(*args)
    summary.get.assert_not_awaited()
    message.chat.type = "private"
    await owner.shortcut(*args)
    text = message.answer.await_args.args[0]
    back = message.answer.await_args.kwargs["reply_markup"].inline_keyboard[-1][0]
    assert back.text == "В меню" and back.callback_data == "owner:menu"
    assert "Регистрация — открыта для всех" in text
    assert "Платежи — отключены" in text and "подписок — 5" in text and "Чеки" not in text


async def test_snapshot(tmp_path, monkeypatch):
    plan = Plan.load(
        {
            "owner": 10,
            "bot": 20,
            "chat": -123,
            "topic": None,
            "nodes": {"edge": {"roles": ["edge"], "streams": {"OUTLINE": 120}}},
        },
        10,
        20,
    )
    node = {"streams": {"OUTLINE": {"result": "ok", "at": 100}}, "current": {}}
    (tmp_path / "monitor.json").write_text(
        json.dumps({"route": plan.route, "nodes": {"edge": node}})
    )
    report = snapshot(plan, tmp_path, 120)
    assert "1 из 1" in report
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "1")
    monkeypatch.setattr(service_status, "configured", lambda *_: plan)
    redis = AsyncMock()
    redis.get.side_effect = [fingerprint(plan), report.encode(), fingerprint(plan), None]
    assert await owner.monitor_status(redis, 20, 10) == report
    assert "Свежей сводки пока нет" in await owner.monitor_status(redis, 20, 10)


def test_access_modes():
    for mode in AccessMode:
        for registration in (True, False):
            for payments in (True, False):
                for storefront in (True, False):
                    access = AccessSettingsDto(
                        mode=mode,
                        registration_allowed=registration,
                        payments_allowed=payments,
                        storefront=storefront,
                    )
                    text = service_status.access_summary(access)
                    assert text.count("Регистрация") == text.count("Платежи") == 1
                    assert ("Регистрация — закрыта" in text) == (not access.can_register())
                    assert ("Платежи — разрешены" in text) == (
                        payments and mode != AccessMode.RESTRICTED and not storefront
                    )
                    if mode == AccessMode.INVITED and registration:
                        assert "по приглашению" in text


async def test_monitor_disabled_and_failure(monkeypatch):
    redis = AsyncMock()
    monkeypatch.delenv("DOBBY_MONITOR_ENABLED", raising=False)
    assert await owner.monitor_status(redis, 20, 10) == "Модуль отключён"
    redis.get.assert_not_awaited()
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "1")
    monkeypatch.setattr(service_status, "configured", Mock(side_effect=ValueError()))
    assert "Не удалось" in await owner.monitor_status(redis, 20, 10)


def test_access_icons(monkeypatch):
    monkeypatch.setattr(branding, "ICONS", {"pay": "123", "invite": "456"})
    text = service_status.access_summary(AccessSettingsDto(storefront=True))
    assert 'emoji-id="123"' in text and 'emoji-id="456"' in text
    assert "Пробный доступ — отключён" in text
    assert "Только просмотр тарифов" in text


async def test_return_to_menu_only_from_private_owner_chat():
    manager = AsyncMock()
    config = SimpleNamespace(bot=SimpleNamespace(owner_id=10))
    user = SimpleNamespace(role=Role.OWNER, telegram_id=10)
    message = owner.Message(message_id=3, date=1700000000, chat={"id": 10, "type": "private"})
    callback = SimpleNamespace(
        message=message, from_user=SimpleNamespace(id=11), data="owner:menu", answer=AsyncMock()
    )
    await owner.navigate(callback, user, config, manager, None, None, None, None)
    manager.start.assert_not_awaited()
    callback.from_user.id = 10
    await owner.navigate(callback, user, config, manager, None, None, None, None)
    manager.start.assert_awaited_once_with(
        state=owner.MainMenu.MAIN, mode=owner.StartMode.RESET_STACK, show_mode=owner.ShowMode.SEND
    )
