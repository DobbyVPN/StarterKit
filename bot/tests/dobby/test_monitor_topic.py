"""Adapter tests with no real Telegram, DB, Taskiq broker or Redis connections."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from redis.asyncio import Redis

from src.core import branding
from src.core.config import AppConfig
from src.core.enums import Role
from src.infrastructure.taskiq.tasks import dobby_monitor
from src.infrastructure.taskiq.tasks.dobby_monitor import Topic
from src.monitoring.engine import text
from src.monitoring.observer import Plan
from src.monitoring.route import activation, fingerprint, new_approval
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
        chat_id=chat, message_thread_id=42, text="down", parse_mode="HTML", protect_content=False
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
    t.redis.set.assert_awaited_once()
    key, value = t.redis.set.await_args.args
    assert key == "monitor:approved:20" and activation(t.plan, value)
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
    assert run.await_args.kwargs["session"] == ""
    value = new_approval(t.plan)
    t.redis.get.return_value = value
    await task(dishka_container=container)
    assert run.await_args.kwargs["session"] == activation(t.plan, value)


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
    t.redis.set.assert_awaited_once()
    key, value = t.redis.set.await_args.args
    assert key == "monitor:approved:20" and activation(t.plan, value)
    mid = await t.publish(room, None, "down", None)
    await t.publish(room, None, "updated", mid)
    await t.publish(room, None, "recovered", None)
    t.bot.edit_message_text.assert_awaited_once_with(
        chat_id=room, message_id=125, text="updated", parse_mode="HTML"
    )
    assert [c.kwargs for c in t.bot.send_message.await_args_list] == [
        {"chat_id": room, "text": body, "parse_mode": "HTML", "protect_content": False}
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


@pytest.mark.parametrize("themed", [True, False])
async def test_monitor_icons(monkeypatch: pytest.MonkeyPatch, themed: bool) -> None:
    topic = setup_topic(None)
    icons = {"net": "123", "clock": "456", "renew": "789"} if themed else {}
    if themed:
        icons.update(status_warn="111", search="222", shield="333")
    monkeypatch.setattr(branding, "ICONS", icons)
    for detail, mid, status in (
        ("Недоступен профиль — XRAY", None, "⚠️"),
        ("Внешний IP такой же, как без VPN — XRAY", 125, "⚠️"),
        ("", None, "🛡️"),
    ):
        body = text("edge", "vpn", detail, 1700000000, {"XRAY": {}})
        await topic.publish(topic.plan.chat, None, body, mid)
        method = topic.bot.edit_message_text if mid else topic.bot.send_message
        rendered = method.await_args.kwargs["text"]
        assert status in rendered.split("</b>")[0] and "[[" not in rendered
        assert rendered.count("<tg-emoji") == (4 + bool(detail) if themed else 0)
        assert "·" not in rendered
        assert rendered.index("📅") < rendered.index("15.11") < rendered.index("🕓")
        assert "01:13 МСК" in rendered
        if themed:
            assert '<tg-emoji emoji-id="789">📅</tg-emoji>' in rendered
            assert '<tg-emoji emoji-id="123">🌐</tg-emoji> edge (Xray)' in rendered
            assert '<tg-emoji emoji-id="456">🕓</tg-emoji> <i>' in rendered
        else:
            assert "🌐 edge (Xray)" in rendered and "🕓 <i>" in rendered


@pytest.mark.parametrize("thread", [None, 42])
async def test_connected_uses_current_approval_only(thread: int | None, tmp_path) -> None:
    t = setup_topic(thread)
    value = new_approval(t.plan)
    t.redis.get.return_value = value
    session = activation(t.plan, value)
    assert session
    t.session = session
    for _ in range(2):
        await dobby_monitor.tick(
            t.plan, tmp_path / "in", tmp_path, 1700000000, t.publish, session=session
        )
    t.bot.send_message.assert_awaited_once()
    sent = t.bot.send_message.await_args.kwargs
    assert sent["chat_id"] == t.plan.chat and sent.get("message_thread_id") == thread
    assert "Мониторинг подключён" in sent["text"] and "Ждём результаты" in sent["text"]
    assert "·" not in sent["text"] and "[[" not in sent["text"]
    for changed in (None, new_approval(t.plan), value + b"bad"):
        t.redis.get.return_value = changed
        with pytest.raises(ValueError):
            await t.publish(t.plan.chat, thread, "stale", None)
    t.bot.send_message.assert_awaited_once()


def migrated_group():
    from aiogram.exceptions import TelegramMigrateToChat  # noqa: PLC0415
    from aiogram.methods import GetChatMemberCount  # noqa: PLC0415

    topic = setup_topic(None, -12345)
    new = -1001234567890
    topic.bot.get_chat_member_count.side_effect = TelegramMigrateToChat(
        method=GetChatMemberCount(chat_id=topic.plan.chat),
        message="upgraded",
        migrate_to_chat_id=new,
    )
    target = topic.bot.get_chat.return_value
    target.id = new
    target.permissions = SimpleNamespace(can_send_messages=True)
    topic.bot.get_chat_member.side_effect = lambda chat_id, user_id: SimpleNamespace(
        status="creator" if user_id == 10 else "member"
    )
    return topic, new


async def test_migration_requires_private_confirmation(monkeypatch):
    from src.telegram.monitor_migration import check_migration  # noqa: PLC0415

    topic, new = migrated_group()
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "1")
    monkeypatch.setattr(monitor, "configured", lambda *_: topic.plan)
    message = SimpleNamespace(
        chat=SimpleNamespace(id=10, type="private"),
        from_user=SimpleNamespace(id=10),
        answer=AsyncMock(),
    )
    user = SimpleNamespace(telegram_id=10, role=Role.OWNER)
    cfg = SimpleNamespace(bot=SimpleNamespace(owner_id=10))
    cmd = SimpleNamespace(command="monitor_on", args=str(new))
    args = (message, cmd, user, cfg, topic.redis, topic.bot)
    topic.redis.set.side_effect = [True, True, False]
    await check_migration(topic.bot, topic.redis, topic.plan, "")
    await check_migration(topic.bot, topic.redis, topic.plan, "")
    topic.bot.send_message.assert_awaited_once()
    prompt = topic.bot.send_message.await_args.kwargs
    assert prompt["chat_id"] == 10 and f"/monitor_on {new}" in prompt["text"]
    assert all(c.args[0].startswith("monitor:migration:") for c in topic.redis.set.await_args_list)
    topic.redis.set.reset_mock(side_effect=True)
    topic.bot.send_message.reset_mock()
    with pytest.raises(ValueError):
        await topic.publish(topic.plan.chat, None, "alert", None)
    topic.bot.send_message.assert_not_awaited()
    message.chat.type = "group"
    await monitor.monitor_route(*args)
    message.chat.type = "private"
    user.role = Role.ADMIN
    await monitor.monitor_route(*args)
    user.role = Role.OWNER
    for cmd.args in (str(new - 1), str(topic.plan.chat), f"{new} 42"):
        await monitor.monitor_route(*args)
    topic.redis.set.assert_not_awaited()
    cmd.args = str(new)
    await monitor.monitor_route(*args)
    topic.redis.set.assert_awaited_once()
    key, value = topic.redis.set.await_args.args
    assert key == "monitor:approved:20"
    session = activation(topic.plan, value)
    assert session
    assert activation(topic.plan, value[:-1] + b"1") is None
    assert activation(setup_topic(None, -9876).plan, value) is None
    topic.session = session
    topic.redis.get.return_value = value.decode()
    await topic.publish(topic.plan.chat, None, "alert", None)
    assert topic.bot.send_message.await_args.kwargs["chat_id"] == new
    topic.redis.get.return_value = None
    with pytest.raises(ValueError):
        await topic.publish(topic.plan.chat, None, "alert", None)
    topic.bot.send_message.assert_awaited_once()


@pytest.mark.parametrize("reason", ["public", "forum", "cannot_send", "left", "not_admin"])
async def test_unsafe_migration_rejected(reason):
    from src.telegram.monitor_migration import validate_successor  # noqa: PLC0415

    topic, new = migrated_group()
    target = topic.bot.get_chat.return_value
    if reason == "public":
        target.username = "public"
    elif reason == "forum":
        target.is_forum = True
    elif reason == "cannot_send":
        target.permissions.can_send_messages = False
    else:
        topic.bot.get_chat_member.side_effect = [
            SimpleNamespace(status="member" if reason == "not_admin" else "creator"),
            SimpleNamespace(status="left" if reason == "left" else "member"),
        ]
    with pytest.raises(ValueError):
        await validate_successor(topic.bot, topic.plan, new)
