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


def setup_topic(thread: int | None = 42, room: int = -1001234567890) -> Topic:
    plan = Plan.load(
        {
            "owner": 10,
            "bot": 20,
            "chat": room,
            "topic": thread,
            "nodes": {"edge": {"roles": ["edge"], "streams": {"OUTLINE": 120}}},
        },
        10,
        20,
    )
    bot = AsyncMock()
    bot.id = plan.bot
    chat = SimpleNamespace(
        id=plan.chat,
        type="supergroup",
        is_forum=thread is not None,
        username=None,
        active_usernames=None,
    )
    bot.get_chat.return_value = chat
    bot.send_message.return_value = SimpleNamespace(
        chat=chat, message_thread_id=thread, message_id=125
    )
    redis = AsyncMock()
    redis.get.return_value = fingerprint(plan).decode()
    return Topic(bot, redis, plan)


async def test_exact_delivery_and_edit() -> None:
    topic = setup_topic()
    chat = topic.plan.chat
    assert await topic.publish(chat, 42, "down", None) == 125
    topic.bot.send_message.assert_awaited_once_with(
        chat_id=chat, message_thread_id=42, text="down", parse_mode="HTML", protect_content=True
    )
    assert await topic.publish(chat, 42, "updated", 125) == 125
    topic.bot.edit_message_text.assert_awaited_once_with(
        chat_id=chat, message_id=125, text="updated", parse_mode="HTML"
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


@pytest.mark.parametrize("kind,room", [("group", -32145), ("supergroup", -1001234567890)])
async def test_closed_room(kind, room, monkeypatch):
    t = setup_topic(None, room)
    target = t.bot.get_chat.return_value
    target.type = kind
    target.is_forum = None
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "1")
    monkeypatch.setattr(monitor, "configured", lambda *_: t.plan)
    message = SimpleNamespace(
        chat=SimpleNamespace(id=10, type="private"),
        from_user=SimpleNamespace(id=10),
        answer=AsyncMock(),
    )
    user = SimpleNamespace(telegram_id=10, role=Role.OWNER)
    config = SimpleNamespace(bot=SimpleNamespace(owner_id=10))
    cmd = SimpleNamespace(command="monitor_on", args=str(room))
    args = (message, cmd, user, config, t.redis, t.bot)
    message.from_user.id = 11
    await monitor.monitor_route(*args)
    message.from_user.id = 10
    for cmd.args in (str(room - 1), f"{room} 42", ""):
        await monitor.monitor_route(*args)
    t.redis.set.assert_not_awaited()
    cmd.args = str(room)
    await monitor.monitor_route(*args)
    t.redis.set.assert_awaited_once_with("monitor:approved:20", fingerprint(t.plan))
    mid = await t.publish(room, None, "down", None)
    await t.publish(room, None, "updated", mid)
    await t.publish(room, None, "recovered", None)
    t.bot.edit_message_text.assert_awaited_once_with(
        chat_id=room, message_id=125, text="updated", parse_mode="HTML"
    )
    assert [c.kwargs for c in t.bot.send_message.await_args_list] == [
        {"chat_id": room, "text": body, "parse_mode": "HTML", "protect_content": True}
        for body in ("down", "recovered")
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"type": "channel"},
        {"type": "private"},
        {"id": -3333},
        {"is_forum": True},
        {"username": "public"},
        {"active_usernames": ["alias"]},
    ],
)
async def test_reject_changed_room(change):
    t = setup_topic(None)
    vars(t.bot.get_chat.return_value).update(change)
    for mid in (None, 125):
        with pytest.raises(ValueError):
            await t.publish(t.plan.chat, None, "down", mid)
    t.bot.send_message.assert_not_awaited()
    t.bot.edit_message_text.assert_not_awaited()


async def test_forum_approval_cannot_authorize_group():
    t = setup_topic(None)
    t.redis.get.return_value = fingerprint(setup_topic().plan)
    for chat, thread in [(t.plan.chat, None), (t.plan.chat, 42), (-321, None)]:
        with pytest.raises(ValueError):
            await t.publish(chat, thread, "down", None)
    t.bot.send_message.assert_not_awaited()
