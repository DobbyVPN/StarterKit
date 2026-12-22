# ruff: noqa: PLC0415
import asyncio
import os
from datetime import timedelta

import pytest
from dishka import Scope
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import SubscriptionDao
from src.core.seller import require_sales
from src.infrastructure.dobby.config import DobbyConfig
from src.infrastructure.dobby.manual import decide, state
from tests.dobby import test_db_flow
from tests.dobby.test_promocode_flow import buyer

container = test_db_flow.container
pytestmark = pytest.mark.skipif(os.getenv("DOBBY_DB_TESTS") != "1", reason="needs Postgres")


async def test_manual_lifecycle(container, monkeypatch):
    customer = await buyer(container)
    uid = customer.telegram_id
    owner = 777
    cfg = DobbyConfig(
        sftp_host="test",
        sftp_user="test",
        subscription_url_template="https://test.example.org/{id}",
    )

    async def change(actor, version, action):
        async with container(scope=Scope.REQUEST) as req:
            await decide(
                await req.get(AsyncSession),
                await req.get(SubscriptionDao),
                cfg,
                owner,
                actor,
                uid,
                version,
                action,
            )

    async def read():
        async with container(scope=Scope.REQUEST) as req:
            return await state(await req.get(AsyncSession), customer.id), await (
                await req.get(SubscriptionDao)
            ).get_current(customer.id)

    with pytest.raises(PermissionError):
        await change(owner, 0, "30")
    monkeypatch.setenv("DOBBY_ACCESS_MODE", "manual")
    with pytest.raises(PermissionError):
        require_sales()
    with pytest.raises(PermissionError):
        await change(uid, 0, "request")
    monkeypatch.setenv("DOBBY_ACCESS_REQUESTS", "1")
    await change(uid, 0, "request")
    with pytest.raises(ValueError):
        await change(uid, 0, "request")
    with pytest.raises(PermissionError):
        await change(uid, 1, "30")
    await change(owner, 1, "deny")
    assert (await read())[0] == ("denied", 2)
    await change(uid, 2, "request")
    results = await asyncio.gather(
        change(owner, 3, "30"), change(owner, 3, "30"), return_exceptions=True
    )
    assert results.count(None) == 1
    assert sum(isinstance(e, ValueError) for e in results) == 1
    status, first = await read()
    assert status == ("granted", 4) and first.is_active
    await change(owner, 4, "90")
    _, second = await read()
    assert first.url == second.url and second.expire_at == first.expire_at + timedelta(days=90)
    await change(owner, 5, "revoke")
    assert not (await read())[1].is_active
    await change(owner, 6, "0")
    _, last = await read()
    assert last.url != second.url and last.expire_at.year == 2099


async def test_manual_menu(container, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from aiogram.types import Message

    from src.core.config import AppConfig
    from src.infrastructure.dobby.key_delivery import key_ready_keyboard
    from src.infrastructure.services.command import owner_commands
    from src.telegram.routers.manual import customer, handle, owner_page

    monkeypatch.setenv("DOBBY_ACCESS_MODE", "manual")
    monkeypatch.setenv("DOBBY_ACCESS_REQUESTS", "0")
    user = await buyer(container)
    async with container(scope=Scope.REQUEST) as req:
        db = await req.get(AsyncSession)
        subs = await req.get(SubscriptionDao)

        async def labels():
            _, rows = await customer(db, subs, AsyncMock(), user.id, "support")
            return [r.callback_data for r in rows]

        assert "request:0" not in await labels()
        monkeypatch.setenv("DOBBY_ACCESS_REQUESTS", "1")
        assert "request:0" in await labels()
        cfg = DobbyConfig()
        body, buttons = await owner_page(
            ["start"], db, subs, cfg, 777, AsyncMock(), AsyncMock(), AsyncMock()
        )
        assert "Активных доступов" in body and "pending:0" in [b.callback_data for b in buttons]
        assert not {"receipts", "access"} & {c.command for c in owner_commands()}
        assert (
            key_ready_keyboard("https://test.example.org").inline_keyboard[1][0].callback_data
            == "apps"
        )
        event = Message.model_validate(
            {
                "message_id": 1,
                "date": 1234567890,
                "chat": {"type": "private", "id": user.telegram_id},
                "from": {"id": user.telegram_id, "is_bot": False, "first_name": "test"},
                "text": "/grant 123 90",
            }
        )
        with patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            await handle(
                event,
                SimpleNamespace(id=user.id, telegram_id=user.telegram_id),
                AsyncMock(),
                AppConfig.get(),
                db,
                subs,
                cfg,
                AsyncMock(),
                AsyncMock(),
                AsyncMock(),
            )
            assert "Доступ предоставляет" in answer.await_args.args[0]


async def test_offline_account(container, monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from src.application.common.dao import UserDao
    from src.core.enums import AuthType
    from src.core.seller import requests_enabled
    from src.infrastructure.dobby.manual import AccessError, create_account
    from src.infrastructure.dobby.snapshot import load_snapshot
    from src.telegram.routers.manual import owner_page

    monkeypatch.setenv("DOBBY_ACCESS_MODE", "manual")
    monkeypatch.setenv("DOBBY_OWNER_ONLY", "1")
    monkeypatch.setenv("DOBBY_ACCESS_REQUESTS", "1")
    assert not requests_enabled()
    owner = 777
    name = f"Demo {uuid4().hex}"
    bot, live = AsyncMock(), AsyncMock()
    live.is_live.return_value = False
    cfg = DobbyConfig(
        sftp_host="test",
        sftp_user="test",
        subscription_url_template="https://test.example.org/{id}",
    )

    async with container(scope=Scope.REQUEST) as req:
        db = await req.get(AsyncSession)
        subs = await req.get(SubscriptionDao)

        async def page(*parts):
            return await owner_page(list(parts), db, subs, cfg, owner, bot, AsyncMock(), live)

        with pytest.raises(PermissionError):
            await create_account(db, owner, 123, name)
        with pytest.raises(AccessError):
            await create_account(db, owner, owner, " ")
        _, menu = await page("start")
        assert "add" in [b.callback_data for b in menu]
        assert not {"me", "pending:0"} & {b.callback_data for b in menu}
        body, options = await page("add", *name.split())
        assert name in body and "без Telegram" in body
        confirm = options[0].callback_data.split(":")
        ref = confirm[1]
        assert ref.startswith("m")
        uid = int(ref[1:])
        user = await (await req.get(UserDao)).get_by_id(uid)
        assert user.telegram_id is None and user.auth_type == AuthType.MANUAL
        with pytest.raises(AccessError):
            await page("add", name.upper())
        _, entries = await page("users", "0")
        assert f"person:{ref}" in [b.callback_data for b in entries]
        _, choices = await page(*confirm)
        apply = choices[0].callback_data.split(":")
        body, buttons = await page(*apply)
        assert "Готовим ключ" in body and all(not b.copy_text for b in buttons)
        first = await subs.get_current(uid)
        assert str(first.user_remna_id) in [str(x.id) for x in await load_snapshot(db)]
        with pytest.raises(AccessError):
            await page(*apply)
        live.is_live.return_value = True
        _, buttons = await page("person", ref)
        assert buttons[0].copy_text.text == first.url
        _, choices = await page("grant", ref, "45")
        await page(*choices[0].callback_data.split(":"))
        second = await subs.get_current(uid)
        assert second.url == first.url and second.expire_at == first.expire_at + timedelta(days=45)
        _, buttons = await page("apply", ref, "2", "revoke")
        assert all(not b.copy_text for b in buttons)
        assert str(first.user_remna_id) not in [str(x.id) for x in await load_snapshot(db)]
        bot.send_message.assert_not_called()


async def test_private_gate(monkeypatch):
    from unittest.mock import AsyncMock

    from aiogram import Bot
    from aiogram.types import Update

    from src.core.config import AppConfig
    from src.core.seller import owner_only
    from src.telegram.dispatcher import get_dispatcher

    monkeypatch.setenv("DOBBY_ACCESS_MODE", "manual")
    monkeypatch.setenv("DOBBY_OWNER_ONLY", "1")
    config = AppConfig.get()
    owner = config.bot.owner_id
    dp = get_dispatcher(config)
    bot = Bot(token="111111:dummy")
    hit = AsyncMock()

    async def record(event):
        await hit(event)

    dp.message.register(record)
    dp.callback_query.register(record)

    async def send(sender, chat, callback=False):
        user = {"id": sender, "is_bot": False, "first_name": "Mock"}
        msg = {
            "message_id": 12,
            "date": 1234567890,
            "from": user,
            "text": "/start",
            "chat": {"id": chat, "type": "private" if chat > 0 else "group"},
        }
        payload = (
            {
                "callback_query": {
                    "id": "a",
                    "from": user,
                    "chat_instance": "a",
                    "message": msg,
                    "data": "users:0",
                }
            }
            if callback
            else {"message": msg}
        )
        await dp.feed_update(bot, Update.model_validate({"update_id": 1, **payload}))

    try:
        for cb in (True, False):
            await send(owner + 1, owner + 1, cb)
            await send(owner, -99, cb)
            await send(owner + 1, owner, cb)
        hit.assert_not_called()
        await send(owner, owner)
        await send(owner, owner, True)
        assert hit.await_count == 2
    finally:
        await dp.storage.close()
        await bot.session.close()
    monkeypatch.setenv("DOBBY_OWNER_ONLY", "bad")
    with pytest.raises(ValueError):
        owner_only()
    monkeypatch.setenv("DOBBY_ACCESS_MODE", "sales")
    assert not owner_only()
