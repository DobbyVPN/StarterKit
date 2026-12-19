import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from src.core.enums import Role
from src.infrastructure.services.command import CommandService
from src.monitoring.observer import Plan
from src.monitoring.route import fingerprint
from src.monitoring.status import snapshot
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
                access=SimpleNamespace(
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
    assert "Платежи закрыты" in text and "подписок — 5" in text and "Чеки" not in text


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
    monkeypatch.setattr(owner, "configured", lambda *_: plan)
    redis = AsyncMock()
    redis.get.side_effect = [fingerprint(plan), report.encode(), fingerprint(plan), None]
    assert await owner.monitor_status(redis, 20, 10) == report
    assert "Свежей сводки пока нет" in await owner.monitor_status(redis, 20, 10)
