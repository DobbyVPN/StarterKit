"""Optional monitor. Only the worker gets the read-only, sanitized inbox."""

import asyncio
import json
import os
import time
from dataclasses import dataclass
from typing import Any, TypedDict

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from dishka.integrations.taskiq import FromDishka, inject
from loguru import logger
from redis.asyncio import Redis

from src.core.branding import personalize
from src.core.config import AppConfig
from src.infrastructure.dobby.signals import signal
from src.infrastructure.taskiq.broker import broker
from src.infrastructure.taskiq.schedules import MONITOR_LABELS
from src.monitoring.observer import Plan, tick
from src.monitoring.route import (
    ROOT,
    activation,
    approval_key,
    configured,
    destination,
    matches_target,
)
from src.monitoring.status import snapshot, status_key
from src.telegram.monitor_migration import check_migration


class _ThreadOptions(TypedDict, total=False):
    message_thread_id: int


@dataclass
class Topic:
    bot: Bot
    redis: Redis
    plan: Plan
    session: str = ""

    async def publish(self, chat: int, topic: int | None, body: str, mid: int | None) -> int:
        if [chat, topic] != self.plan.route[-2:]:
            raise ValueError
        bot, plan = self.bot, self.plan
        delivery = destination(plan, self.session)
        chat = delivery.chat
        target = await bot.get_chat(chat_id=chat)
        if activation(plan, await self.redis.get(approval_key(bot.id))) != self.session:
            raise ValueError
        if not matches_target(delivery, target):
            raise ValueError
        body = personalize(body)
        if mid is not None:
            try:
                await bot.edit_message_text(
                    chat_id=chat, message_id=mid, text=body, parse_mode="HTML"
                )
            except TelegramBadRequest as exc:
                if "message is not modified" not in exc.message:
                    raise
            return mid
        thread: _ThreadOptions = {}
        if topic is not None:
            thread["message_thread_id"] = topic
        msg = await bot.send_message(
            chat_id=chat,
            **thread,
            text=body,
            parse_mode="HTML",
            protect_content=False,
        )
        if msg.chat.id != chat or msg.message_thread_id != topic:
            raise ValueError
        return msg.message_id


@broker.task(**MONITOR_LABELS)
@inject(patch_module=True)
async def monitor_task(
    bot: FromDishka[Bot], config: FromDishka[AppConfig], redis: FromDishka[Redis]
) -> None:
    if os.getenv("DOBBY_MONITOR_ENABLED") != "1":
        return
    try:
        key = approval_key(bot.id)
        plan = configured(config.bot.owner_id, bot.id)
        session = activation(plan, await redis.get(key))
        if session is None:
            return

        try:
            await check_migration(bot, redis, plan, session)
        except Exception:
            logger.warning("Cannot check monitor group migration")
        failures = await tick(
            plan,
            ROOT / "inbox",
            ROOT / "state",
            int(time.time()),
            Topic(bot, redis, plan, session).publish,
            session=session,
            delivery_chat=destination(plan, session).chat,
        )
        if failures:
            await signal(redis, "monitor", failure=True)
            logger.error("Monitor delivery failed. No alternative destination used")
        panel: dict[str, Any] = {}
        report = await asyncio.to_thread(snapshot, plan, ROOT / "state", int(time.time()), panel)
        if failures:
            report += "\nОшибка доставки уведомлений"
        key = status_key(plan, session)
        async with redis.pipeline(transaction=True) as pipe:
            pipe.set(key, report, ex=180)
            pipe.set(key + ":panel", json.dumps(panel), ex=180)
            await pipe.execute()
    except Exception:
        await signal(redis, "monitor", failure=True)
        logger.error("Monitor unavailable. Check owner route, inbox and persistent state")
