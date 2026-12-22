"""Limit Telegram retries to idempotent calls made by the startup task."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from aiogram import Bot
from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType
from aiogram.exceptions import (
    TelegramEntityTooLarge,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.methods import (
    DeleteMyCommands,
    DeleteWebhook,
    GetMe,
    GetWebhookInfo,
    SetMyCommands,
    SetWebhook,
)
from aiogram.methods.base import Response, TelegramMethod, TelegramType
from loguru import logger

from src.core.safe_log import StartupStage, error_kind


def retryable_request(method: TelegramMethod[Any]) -> bool:
    if isinstance(method, (SetWebhook, DeleteWebhook)):
        return not method.drop_pending_updates
    return isinstance(method, (GetMe, GetWebhookInfo, SetMyCommands, DeleteMyCommands))


class Startup(BaseRequestMiddleware):
    def __init__(self) -> None:
        self.stage = StartupStage.SERVICES
        self.task = asyncio.current_task()
        self.bot: Bot | None = None

    def attach(self, bot: Bot) -> None:
        bot.session.middleware.register(self)
        self.bot = bot

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType[TelegramType],
        bot: Bot,
        method: TelegramMethod[TelegramType],
    ) -> Response[TelegramType]:
        if asyncio.current_task() is not self.task or not retryable_request(method):
            return await make_request(bot, method)

        for delay in (2, 5, 10):
            try:
                return await make_request(bot, method)
            except TelegramEntityTooLarge:
                raise
            except (
                TelegramNetworkError,
                TelegramServerError,
                TimeoutError,
                TelegramRetryAfter,
            ) as exc:
                wait = delay
                if isinstance(exc, TelegramRetryAfter):
                    wait = max(delay, exc.retry_after)
                logger.bind(startup_stage=self.stage, startup_kind=error_kind(exc)).warning(
                    "Retrying startup"
                )
                await asyncio.sleep(wait)
        return await make_request(bot, method)


@contextmanager
def startup_checks() -> Iterator[Startup]:
    checks = Startup()
    try:
        yield checks
    except Exception as exc:
        logger.bind(startup_stage=checks.stage, startup_kind=error_kind(exc)).error(
            "Startup failed"
        )
        raise
    finally:
        if checks.bot is not None:
            checks.bot.session.middleware.unregister(checks)
