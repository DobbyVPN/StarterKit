import asyncio
import os
import random
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from dishka import Scope
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import UserDao
from src.application.common.uow import UnitOfWork
from src.application.dto import UserDto
from src.core.enums import Role
from src.infrastructure.dobby import release_delivery
from src.infrastructure.dobby.release_delivery import (
    deliver,
    pending,
    remember,
    set_alerts,
    subscribed,
)
from src.infrastructure.dobby.releases import APP, app_notice, latest, parse_release
from src.infrastructure.taskiq.schedules import PERIODIC
from src.infrastructure.taskiq.tasks import update
from tests.dobby import test_db_flow

container = test_db_flow.container


def payload(tag="v1.5.0", repo=APP):
    return {
        "tag_name": tag,
        "html_url": f"https://github.com/{repo}/releases/tag/{tag}",
        "draft": False,
        "prerelease": False,
        "published_at": datetime.now(timezone.utc).isoformat(),
        "body": "## Новое\n- Исправили <ошибку>\nhttps://invalid.example",
    }


@pytest.mark.parametrize(
    "bad",
    [
        {"tag_name": "v1.2.3-beta"},
        {"prerelease": True},
        {"draft": True},
        {"tag_name": "v2.1"},
        {"html_url": "https://example.org"},
        {"published_at": "bad"},
        {"published_at": "2099-01-01T10:10:00Z"},
    ],
)
def test_unstable(bad):
    assert parse_release(APP, payload() | bad) is None


def test_platforms():
    data = payload()
    prefix = f"https://github.com/{APP}/releases/download/v1.5.0/"
    data["assets"] = [
        {"name": n, "state": "uploaded", "browser_download_url": prefix + n}
        for n in [
            "DobbyVPN-v1.5.0-sign.apk",
            "DobbyVPN-v1.5.0-unsign.apk",
            "debug.apk",
            "dobbyVPN-macos-amd64.pkg",
            "dobbyVPN-macos-aarch64.pkg",
        ]
    ]
    data["assets"].append(
        {
            "name": "dobbyVPN-windows-amd64.msi",
            "state": "uploaded",
            "browser_download_url": "https://invalid.example/evil",
        }
    )
    release = parse_release(APP, data)
    body, markup = app_notice(release)
    assert "&lt;ошибку&gt;" in body and "invalid.example" not in body
    links = [b.url for row in markup.inline_keyboard for b in row if b.url]
    assert len(links) == 5
    assert all(url.startswith((prefix, release.url, "https://apps.apple.com/")) for url in links)
    assert sum(url.endswith("-sign.apk") for url in links) == 1


@pytest.mark.skipif(os.getenv("DOBBY_DB_TESTS") != "1", reason="needs Postgres")
async def test_release_delivery(container, monkeypatch):
    clock = Mock(return_value=True)
    monkeypatch.setattr(release_delivery, "in_window", clock)
    tid = random.randint(10**12, 10**13)
    async with container(scope=Scope.REQUEST) as request:
        dao = await request.get(UserDao)
        uow = await request.get(UnitOfWork)
        async with uow:
            user = await dao.create(UserDto(telegram_id=tid, name="Test", referral_code=f"r{tid}"))
            await uow.commit()
    await test_db_flow.take_trial(container, user.id)
    bot = AsyncMock()

    async def send(tag):
        async with container(scope=Scope.REQUEST) as request:
            db = await request.get(AsyncSession)
            await remember(db, parse_release(APP, payload(tag)))
            release = await pending(db, APP)
            if release:
                await deliver(db, bot, 1, release, app_notice(release))

    async with container(scope=Scope.REQUEST) as request:
        db = await request.get(AsyncSession)
        await db.execute(text("DELETE FROM release_channels WHERE channel=:app"), {"app": APP})
        await db.commit()

        def received():
            return sum(c.kwargs["chat_id"] == tid for c in bot.send_message.call_args_list)

        await send("v1.9.9")
        assert received() == 0
        await asyncio.gather(send("v1.10.0"), send("v1.10.0"))
        await send("v1.9.9")
        assert received() == 1
        await set_alerts(db, user.id, False)
        assert not await subscribed(db, user.id)
        await send("v1.10.1")
        await set_alerts(db, user.id, True)
        await send("v1.10.1")
        assert received() == 1
        clock.return_value = False
        await send("v1.11.0")
        assert received() == 1
        release = await pending(db, APP)
        assert release.tag == "v1.11.0"
        clock.side_effect = [True, False]
        await deliver(db, bot, 1, release, app_notice(release))
        assert received() == 1
        clock.side_effect = None
        clock.return_value = True
        await deliver(db, bot, 1, release, app_notice(release))
        assert received() == 2
        await db.execute(text("UPDATE users SET is_blocked=true WHERE id=:uid"), {"uid": user.id})
        await db.commit()
        await send("v2.0.0")
        assert received() == 2


@pytest.mark.skipif(os.getenv("DOBBY_DB_TESTS") != "1", reason="needs Postgres")
async def test_owner_notifications(container, monkeypatch):
    tid = random.randint(10**12, 10**13)
    async with container(scope=Scope.REQUEST) as request:
        dao = await request.get(UserDao)
        uow = await request.get(UnitOfWork)
        async with uow:
            await dao.create(
                UserDto(telegram_id=tid, role=Role.OWNER, name="Owner", referral_code=f"o{tid}")
            )
            await uow.commit()
        db = await request.get(AsyncSession)
        bot, settings = AsyncMock(), AsyncMock()

        enabled = Mock(return_value=False)
        settings.get.return_value.notifications.is_enabled = enabled
        fetch = AsyncMock()
        monkeypatch.setattr(update, "latest", fetch)
        monkeypatch.setattr(update, "__version__", "0.9.0")
        await update.check_kit(db, settings)
        fetch.assert_not_awaited()
        clock = Mock(return_value=False)
        monkeypatch.setattr(release_delivery, "in_window", clock)
        enabled.return_value = True
        for tag in ("v0.8.0", "v0.9.0", "v0.10.0", "v0.10.0"):
            fetch.return_value = parse_release(update.KIT, payload(tag, update.KIT))
            await update.check_kit(db, settings)
            await update.notify_owner(db, bot, tid, settings)
        bot.send_message.assert_not_awaited()
        clock.return_value = True
        await update.notify_owner(db, bot, tid, settings)
        await update.notify_owner(db, bot, tid, settings)
        assert fetch.await_count == 4
        bot.send_message.assert_awaited_once()
        assert bot.send_message.call_args.kwargs["chat_id"] == tid
        assert "v0.10.0" in bot.send_message.call_args.kwargs["text"]


async def test_offline_feed(monkeypatch):
    get = AsyncMock()
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    request = httpx.Request("GET", "https://api.github.com")
    get.return_value = httpx.Response(200, request=request, json=payload())
    assert await latest(APP) is None
    data = payload()
    name = "dobbyVPN-windows-amd64.msi"
    data["assets"] = [
        {
            "name": name,
            "state": "uploaded",
            "browser_download_url": f"https://github.com/{APP}/releases/download/v1.5.0/{name}",
        }
    ]
    get.return_value = httpx.Response(200, request=request, json=data)
    assert (await latest(APP)).tag == "v1.5.0"
    get.return_value = httpx.Response(404, request=request)
    assert await latest(APP) is None
    get.side_effect = httpx.ReadTimeout("offline")
    assert await latest(APP) is None


@pytest.mark.parametrize(
    ("hour", "minute", "allowed"),
    [(6, 59, False), (7, 0, True), (18, 59, True), (19, 0, False), (23, 59, False)],
)
def test_moscow_window(hour, minute, allowed):
    assert (
        release_delivery.in_window(datetime(2026, 1, 1, hour, minute, tzinfo=timezone.utc))
        is allowed
    )


def test_release_crons():
    assert PERIODIC["app_updates:check_app_update"]["schedule"] == [{"cron": "0 */6 * * *"}]
    assert PERIODIC["update:check_bot_update"]["schedule"] == [{"cron": "17 6 * * *"}]
    assert PERIODIC["update:send_release_alerts"]["schedule"] == [{"cron": "*/10 7-18 * * *"}]
