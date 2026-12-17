"""Adapter tests with no real Telegram, DB, Taskiq broker or Redis connections."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from redis.asyncio import Redis

from src.core.config import AppConfig
from src.core.enums import Role
from src.infrastructure.taskiq.tasks import dobby_monitor
from src.infrastructure.taskiq.tasks.dobby_monitor import Topic
from src.monitoring.observer import Plan
from src.monitoring.route import fingerprint
from src.telegram.routers.extra import monitor


def setup_topic() -> Topic:
    plan = Plan.load(
        {
            "owner": 10,
            "bot": 20,
            "chat": -1001234567890,
            "topic": 42,
            "nodes": {"edge": {"roles": ["edge"], "streams": {"OUTLINE": 120}}},
        },
        10,
        20,
    )
    bot = AsyncMock()
    bot.id = plan.bot
    chat = SimpleNamespace(id=plan.chat, is_forum=True)
    bot.get_chat.return_value = chat
    bot.send_message.return_value = SimpleNamespace(chat=chat, message_thread_id=42, message_id=125)
    redis = AsyncMock()
    redis.get.return_value = fingerprint(plan).decode()
    return Topic(bot, redis, plan)


async def test_exact_delivery_and_edit() -> None:
    topic = setup_topic()
    chat = topic.plan.chat
    assert await topic.publish(chat, 42, "down", None) == 125
    topic.bot.send_message.assert_awaited_once_with(
        chat_id=chat, message_thread_id=42, text="down", parse_mode=None, protect_content=True
    )
    assert await topic.publish(chat, 42, "updated", 125) == 125
    topic.bot.edit_message_text.assert_awaited_once_with(
        chat_id=chat, message_id=125, text="updated", parse_mode=None
    )
    topic.bot.send_message.assert_awaited_once()


async def test_no_rerouting_on_error() -> None:
    topic = setup_topic()
    topic.bot.send_message.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        await topic.publish(topic.plan.chat, 42, "down", None)
    topic.bot.send_message.assert_awaited_once()
    topic.bot.edit_message_text.assert_not_awaited()


async def test_disabled_wrong_room_and_wrong_topic() -> None:
    t = setup_topic()
    for chat, thread in [(t.plan.chat, 1), (-1009876543210, 42)]:
        with pytest.raises(ValueError):
            await t.publish(chat, thread, "down", None)
    t.bot.get_chat.return_value.is_forum = False
    with pytest.raises(ValueError):
        await t.publish(t.plan.chat, 42, "down", None)
    t.bot.get_chat.return_value.is_forum = True
    t.redis.get.return_value = None
    with pytest.raises(ValueError):
        await t.publish(t.plan.chat, 42, "down", None)
    t.bot.send_message.assert_not_awaited()


async def test_private_owner_only(monkeypatch: pytest.MonkeyPatch) -> None:
    t = setup_topic()
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "1")
    monkeypatch.setattr(monitor, "configured", lambda *_: t.plan)
    message = SimpleNamespace(
        chat=SimpleNamespace(id=10, type="private"),
        from_user=SimpleNamespace(id=10),
        answer=AsyncMock(),
    )
    user = SimpleNamespace(telegram_id=10, role=Role.ADMIN)
    config = SimpleNamespace(bot=SimpleNamespace(owner_id=10))
    cmd = SimpleNamespace(command="monitor_on", args=f"{t.plan.chat} 42")
    args = (message, cmd, user, config, t.redis, t.bot)
    await monitor.monitor_route(*args)
    user.role = Role.OWNER
    message.chat.type = "supergroup"
    await monitor.monitor_route(*args)
    message.answer.assert_not_awaited()
    message.chat.type = "private"
    cmd.args = f"{t.plan.chat} 1"
    await monitor.monitor_route(*args)
    t.redis.set.assert_not_awaited()
    cmd.args = f"{t.plan.chat} 42"
    await monitor.monitor_route(*args)
    t.redis.set.assert_awaited_once_with("monitor:approved:20", fingerprint(t.plan))
    cmd.command = "monitor_off"
    await monitor.monitor_route(*args)
    t.redis.delete.assert_awaited_once_with("monitor:approved:20")


async def test_worker_does_not_use_default_route(monkeypatch: pytest.MonkeyPatch) -> None:
    t = setup_topic()
    cfg = SimpleNamespace(bot=SimpleNamespace(owner_id=10))
    run = AsyncMock(return_value=0)
    monkeypatch.setattr(dobby_monitor, "tick", run)
    monkeypatch.setattr(dobby_monitor, "configured", lambda *_: t.plan)
    container = AsyncMock()
    dependencies = {Bot: t.bot, Redis: t.redis, AppConfig: cfg}
    container.get.side_effect = lambda cls, *a, **kw: dependencies[cls]
    task = dobby_monitor.monitor_task.original_func
    monkeypatch.delenv("DOBBY_MONITOR_ENABLED", raising=False)
    await task(dishka_container=container)
    t.redis.get.assert_not_awaited()
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "1")
    t.redis.get.return_value = None
    await task(dishka_container=container)
    run.assert_not_awaited()
    t.redis.get.return_value = fingerprint(t.plan)
    await task(dishka_container=container)
    run.assert_awaited_once()
