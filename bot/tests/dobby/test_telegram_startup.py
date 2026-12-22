import asyncio
from copy import copy
from unittest.mock import AsyncMock, Mock, call

import pytest
from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.methods import (
    DeleteMyCommands,
    DeleteWebhook,
    GetMe,
    GetWebhookInfo,
    SendMessage,
    SetMyCommands,
    SetWebhook,
)
from loguru import logger

from src import lifespan as lifecycle
from src.core.logger import LOG_FORMAT
from src.core.safe_log import StartupStage, export, structural
from src.infrastructure.dobby import telegram_startup as startup


@pytest.fixture
def client(monkeypatch):
    bot = Bot("123456:offline")
    request = AsyncMock()
    sleep = AsyncMock()
    monkeypatch.setattr(bot.session, "make_request", request)
    monkeypatch.setattr(startup.asyncio, "sleep", sleep)
    return bot, request, sleep


@pytest.mark.parametrize(
    "method",
    [
        GetMe(),
        GetWebhookInfo(),
        SetWebhook(url="https://example.org"),
        DeleteWebhook(drop_pending_updates=False),
        SetMyCommands(commands=[]),
        DeleteMyCommands(),
    ],
)
async def test_backoff(client, method):
    bot, request, sleep = client
    request.side_effect = [
        TelegramNetworkError(method, "offline"),
        TimeoutError(),
        TelegramServerError(method, "offline"),
        True,
    ]
    with startup.startup_checks() as checks:
        checks.attach(bot)
        assert await bot(method)
    assert sleep.await_args_list == [call(2), call(5), call(10)]
    assert request.await_count == 4
    assert len(bot.session.middleware) == 0


@pytest.mark.parametrize(
    "method",
    [
        DeleteWebhook(drop_pending_updates=True),
        SetWebhook(url="https://example.org", drop_pending_updates=True),
        SendMessage(chat_id=1, text="offline"),
    ],
)
async def test_no_replay(client, method):
    bot, request, sleep = client
    request.side_effect = TimeoutError()
    with pytest.raises(TimeoutError), startup.startup_checks() as checks:
        checks.attach(bot)
        await bot(method)
    assert request.await_count == 1
    sleep.assert_not_awaited()


@pytest.mark.parametrize(
    "error",
    [
        TelegramBadRequest(GetMe(), "bad"),
        TelegramUnauthorizedError(GetMe(), "invalid"),
        asyncio.CancelledError(),
    ],
)
async def test_stop_immediately(client, error):
    bot, request, sleep = client
    request.side_effect = error
    with pytest.raises(type(error)), startup.startup_checks() as checks:
        checks.attach(bot)
        await bot.get_me()
    assert len(bot.session.middleware) == 0
    sleep.assert_not_awaited()


async def test_limit_and_isolation(client):
    bot, request, sleep = client
    request.side_effect = [
        TelegramRetryAfter(GetMe(), "wait", 7),
        True,
        TimeoutError(),
        TimeoutError(),
    ]
    with startup.startup_checks() as checks:
        checks.attach(bot)
        assert await bot.get_me()
        with pytest.raises(TimeoutError):
            await asyncio.create_task(bot.get_me())
    with pytest.raises(TimeoutError):
        await bot.get_me()
    sleep.assert_awaited_once_with(7)


async def test_exhaustion_and_private_diagnostics(client, tmp_path, monkeypatch):
    bot, request, sleep = client
    secret = "123456:private-token https://example.org/test user@example.org"
    request.side_effect = TelegramNetworkError(GetMe(), secret)
    local = copy(logger)
    local._core = type(logger._core)()
    local.configure(patcher=structural)
    path = tmp_path / "diagnostics.log"
    local.add(path, format=LOG_FORMAT)
    monkeypatch.setattr(startup, "logger", local)
    with pytest.raises(TelegramNetworkError), startup.startup_checks() as checks:
        checks.attach(bot)
        checks.stage = StartupStage.BOT_INFO
        await bot.get_me()
    with pytest.raises(ValueError), startup.startup_checks() as checks:
        checks.stage = StartupStage.SETTINGS
        raise ValueError(secret)
    local.remove()
    assert request.await_count == 4
    assert sleep.await_count == 3
    assert len(bot.session.middleware) == 0
    raw = path.read_text()
    assert not any(word in raw for word in secret.split())
    assert raw.count("WARNING") == 3
    errors = export(path, True)
    assert b"src.startup.bot_info:" in errors and b"TelegramNetworkError" in errors
    assert b"src.startup.settings:" in errors and b"ValueError" in errors


async def test_polling_requires_webhook_removal_before_ready(client, monkeypatch):
    bot, request, sleep = client
    request.side_effect = TimeoutError()
    app = Mock()
    container = app.state.dishka_container
    container.get = AsyncMock(return_value=Mock())
    scope = AsyncMock()
    container.return_value = scope
    commands = AsyncMock()
    deps = {Bot: bot, lifecycle.CommandService: commands}
    scope.__aenter__.return_value.get.side_effect = lambda cls: deps.get(cls, AsyncMock())
    app.state.telegram_webhook_endpoint.startup = AsyncMock()
    monkeypatch.setattr(lifecycle, "ensure_defaults", AsyncMock())
    monkeypatch.setattr(lifecycle, "DobbyConfig", Mock(return_value=Mock(telegram_mode="polling")))
    poll = AsyncMock()
    monkeypatch.setattr(lifecycle, "run_polling", poll)
    with pytest.raises(TimeoutError):
        async with lifecycle.lifespan(app):
            pytest.fail("A failed polling setup must prevent readiness")
    commands.setup_commands.assert_awaited_once()
    assert request.await_count == 4
    for attempt in request.await_args_list:
        method = attempt.args[1] if len(attempt.args) > 1 else attempt.kwargs["method"]
        assert isinstance(method, DeleteWebhook) and method.drop_pending_updates is False
    poll.assert_not_called()
    assert sleep.await_args_list == [call(2), call(5), call(10)]
    assert len(bot.session.middleware) == 0


async def test_partial_command_setup_does_not_repeat_completed_request(client):
    bot, request, sleep = client
    request.side_effect = [True, TimeoutError(), True]
    with startup.startup_checks() as checks:
        checks.attach(bot)
        checks.stage = StartupStage.COMMANDS
        await bot.set_my_commands([], language_code="ru")
        await bot.set_my_commands([], language_code="en")
    assert [attempt.args[1].language_code for attempt in request.await_args_list] == [
        "ru",
        "en",
        "en",
    ]
    sleep.assert_awaited_once_with(2)
