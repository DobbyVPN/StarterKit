"""Owner-only operational alerts. Runs in the bot, outside the scheduler it watches."""

import asyncio
import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.branding import personalize
from src.core.seller import manual
from src.infrastructure.database.local_state import LocalState
from src.infrastructure.database.models.portable import timestamp_type
from src.monitoring.history import HISTORY, transition

from .config import DobbyConfig
from .export_job import RedisExportState
from .health import HEALTH, Load, extended, key_stats, pressure, resources, uploaded_pending
from .live_links import RedisLiveLinks
from .signals import PREFIX

MSK = timezone(timedelta(hours=3))
JOBS = {"links": "проверка ссылок", "payments": "сверка платежей", "reminders": "напоминания"}
EVENTS = {
    "key": "Ключ готов, но отправка сообщения не подтверждена",
    "notice": "Не подтверждена отправка сообщения о задержке ключа",
    "reminder": "Не подтверждена отправка напоминания о подписке",
    "admin": "Не подтверждена отправка уведомления администратору",
    "monitor": "Не удалось обновить уведомление мониторинга. Проверьте /monitor",
}


def stamp(ts: int) -> str:
    dt = datetime.fromtimestamp(ts, MSK)
    return f"[[icon:renew|📅]] {dt:%d.%m.%Y}   [[icon:clock|🕓]] {dt:%H:%M} МСК"


def stage(seconds: int) -> int:
    if seconds >= 3600:
        return 2 + seconds // 3600
    return int(seconds >= 900) + int(seconds >= 1800)


@dataclass
class State:
    since: int
    mid: int = 0
    detail: str = ""
    checked: int = 0
    reminded: int = 0
    retry: int = 0
    failed: int = 0
    accepted: int = 0


class Alerts:
    def __init__(self, bot: Bot, owner: int, redis: Redis) -> None:
        self.bot = bot
        self.owner = owner
        self.redis = redis

    async def send(self, body: str, mid: int = 0) -> int:
        body = personalize(body)
        if mid:
            try:
                await self.bot.edit_message_text(
                    chat_id=self.owner,
                    message_id=mid,
                    text=body,
                    parse_mode="HTML",
                    request_timeout=8,
                )
                return mid
            except TelegramBadRequest as exc:
                if "message is not modified" in exc.message:
                    return mid
                if (
                    "message to edit not found" not in exc.message
                    and "message can't be edited" not in exc.message
                ):
                    raise
        msg = await self.bot.send_message(
            chat_id=self.owner,
            text=body,
            parse_mode="HTML",
            protect_content=True,
            request_timeout=8,
        )
        return msg.message_id

    async def delivery_totals(self, state: State, first: bool) -> str:
        sent, failed = await self.redis.mget([PREFIX + "count:key_ok", PREFIX + "count:key"])
        if first:
            state.accepted = int(sent or 0)
            state.failed = int(failed or 0)
        return (
            f"\n\nСообщения с ключом за время сбоя"
            f"\nTelegram принял — {max(0, int(sent or 0) - state.accepted)}"
            f"\nБез подтверждения — {max(0, int(failed or 0) - state.failed)}"
        )

    async def report(
        self,
        name: str,
        now: int,
        since: int,
        title: str,
        detail: str,
        recovery: str,
        delay: int = 0,
    ) -> None:
        key = PREFIX + "incident:" + name
        raw = await self.redis.get(key)
        if not raw and not since:
            return
        state = State(**json.loads(raw)) if raw else State(since)
        if name == "keys":
            recovery += await self.delivery_totals(state, not raw)
        if not raw:
            await self.redis.set(key, json.dumps(asdict(state)))
        await track_alert(self.redis, name, title, state, now, since, delay)
        if now < state.retry:
            return
        try:
            if not since:
                if state.mid:
                    await self.send(
                        f"[[icon:status_check|✅]] <b>{recovery}</b>\n\n{stamp(now)}"
                        f"\nДлительность — {(now - state.since) // 60} мин"
                    )
                elif state.retry:
                    await self.send(
                        f"[[icon:status_warn|⚠️]] <b>Сбой уже завершился</b>\n{title}"
                        f"\n{stamp(state.since)}\nПервое уведомление не подтверждено."
                    )
                await self.redis.delete(key)
                return
            if now - state.since < delay and not state.mid:
                return
            await self.update(state, now, title, detail)
            state.retry = 0
        except Exception as exc:
            logger.warning("Owner alert delivery unconfirmed")
            state.retry = now + max(
                60, exc.retry_after if isinstance(exc, TelegramRetryAfter) else 0
            )
        await self.redis.set(key, json.dumps(asdict(state)))

    async def update(self, state: State, now: int, title: str, detail: str) -> None:
        current = stage(now - state.since)
        content = f"<b>{title}</b>\n{detail}"
        if state.detail != content or now - state.checked >= 60 or state.retry:
            body = (
                f"[[icon:status_warn|⚠️]] {content}\n\nНачало сбоя\n{stamp(state.since)}"
                f"\nПоследняя проверка\n{stamp(now)}"
            )
            if not state.mid:
                state.reminded = current
            state.mid = await self.send(body, state.mid)
            state.detail = content
            state.checked = now
        if current > state.reminded:
            await self.send(
                f"[[icon:bell|🔔]] <b>{title}</b>"
                f"\nСбой продолжается уже {(now - state.since) // 60} мин.\n{detail}"
            )
            state.reminded = current

    async def events(self, now: int) -> None:
        # Keep cumulative counters so concurrent increments during a send are never lost.
        keys = list(EVENTS)
        totals = await self.redis.mget([PREFIX + "count:" + k for k in keys])
        snapshot = {k: int(n or 0) for k, n in zip(keys, totals)}
        saved = json.loads(await self.redis.get(PREFIX + "reported") or "{}")
        if now < saved.get("next", 0):
            return
        lines = []
        for name, n in snapshot.items():
            diff = n - saved.get(name, 0)
            if diff > 0:
                lines.append(f"{EVENTS[name]} — {diff}")
        if lines:
            await self.send(
                "[[icon:status_warn|⚠️]] <b>Нужна проверка</b>\n"
                + stamp(now)
                + "\n\n"
                + "\n".join(lines)
            )
            await self.redis.set(PREFIX + "reported", json.dumps({**snapshot, "next": now + 300}))


async def describe_keys(
    alerts: Alerts, now: int, pending: dict[str, float], outage: bool, title: str, lines: list[str]
) -> str:
    try:
        async with asyncio.timeout(3):
            state = RedisExportState(alerts.redis)
            upload = await state.get_last()
            held = await state.get_held()
            checked = int(await alerts.redis.get(PREFIX + "tick:links") or 0)
            export_live = await alerts.redis.exists("starterkit:worker:tick")
            status = (
                "ошибка"
                if outage
                else "приостановлена"
                if held
                else "нет свежих данных"
                if not export_live
                else "успешно"
                if upload
                else "нет выгрузок"
            )
            if pending:
                oldest = int(min(pending.values()))
                lines.append(f"Дольше всего ждут — {max(0, now - oldest)} с")
            if pending and upload and not outage and not held and export_live:
                stuck = uploaded_pending(
                    upload.keys,
                    DobbyConfig().subscription_url_template,
                    pending,
                    upload.exported_at,
                    checked,
                    now,
                )
                if stuck:
                    title = "Список передан, но новые ссылки не открываются"
                    lines.append(f"Не открываются после выгрузки — {stuck}")
            queue = "\n".join(lines) if 0 <= now - checked < 150 else "Очередь — нет свежих данных"
            await alerts.redis.set(HEALTH + "keys", f"Выгрузка — {status}\n{queue}", ex=120)
            await alerts.redis.set(HEALTH + "delivery", await key_stats(alerts.redis, now), ex=120)
    except Exception:
        logger.warning("Key summary unavailable")
    return title


async def check_keys(alerts: Alerts, now: int, engine: AsyncEngine) -> None:
    store = RedisLiveLinks(alerts.redis)
    async with store.lock():
        pending = await store.pending_since()
    outage = await RedisExportState(alerts.redis).get_outage()
    oldest = int(min(pending.values())) if pending else 0
    since = int(outage.since) if outage else oldest
    if since and oldest:
        since = min(oldest, since)
    title = "Не удаётся выгрузить список ключей" if outage else "Задерживается выдача ключей"
    lines = [f"Ожидают ключ — {len(pending)}"]
    if extended():
        title = await describe_keys(alerts, now, pending, bool(outage), title, lines)
    if outage:
        lines.extend(
            [
                f"Ошибок выгрузки с начала учёта — {outage.attempts}",
                "Новые ключи и отзыв доступа могут задерживаться.",
            ]
        )
    async with engine.connect() as conn:
        owed = await conn.scalar(
            text("""SELECT count(*) FROM key_delays d
            JOIN subscriptions s ON s.id=d.subscription_id
            JOIN users u ON u.current_subscription_id=s.id
            WHERE d.promised_at IS NOT NULL AND d.credited_at IS NULL
            AND s.status='ACTIVE' AND s.expire_at>CURRENT_TIMESTAMP AND NOT u.is_blocked""")
        )
    if owed and not pending and not outage:
        title = "Не подтверждено начисление дня за ожидание"
    if owed:
        lines.append(f"Ожидают обещанный день — {owed}")
        since = since or now
    last = int(await alerts.redis.get(PREFIX + "tick:links") or 0)
    if not since and (
        now - last > 150
        or not await alerts.redis.exists("starterkit:worker:tick")
        or await alerts.redis.exists("dobby:export:held")
    ):
        return
    await alerts.report(
        "keys",
        now,
        since,
        title,
        "\n".join(lines),
        "Ошибок выгрузки нет, очередь ключей пуста.",
        60 if pending or owed else 300,
    )


async def payments(alerts: Alerts, now: int, engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text("""SELECT id,purchase_type,awaiting_access_at
            FROM transactions WHERE awaiting_access_at IS NOT NULL AND NOT is_test
            AND awaiting_access_at <= :threshold
            ORDER BY awaiting_access_at""")
                .bindparams(bindparam("threshold", type_=timestamp_type))
                .columns(awaiting_access_at=timestamp_type),
                {"threshold": datetime.fromtimestamp(now - 60, tz=timezone.utc)},
            )
        ).all()
    ids = ", ".join(f"№{r.id}" for r in rows[:5])
    renew = sum(r.purchase_type == "RENEW" for r in rows)
    if extended():
        await alerts.redis.set(
            HEALTH + "renew",
            f"Оплаченные продления без подтверждения более минуты — {renew}",
            ex=120,
        )
    await alerts.report(
        "paid",
        now,
        int(rows[0].awaiting_access_at.timestamp()) if rows else 0,
        "Оплата прошла, доступ не подтверждён",
        f"Платежей — {len(rows)}\nИз них продлений — {renew}\nЗаказы {ids}"
        "\nСверьте платёж и срок подписки перед ручным начислением.",
        "Незавершённых оплаченных заказов больше нет",
    )


async def watchdog(alerts: Alerts, now: int, started: int, polling: bool) -> None:
    redis = alerts.redis
    jobs = ["links"] if manual() else list(JOBS)
    if polling:
        at = int(await redis.get(PREFIX + "tick:polling") or started)
        await alerts.report(
            "polling",
            now,
            at if now - at >= 120 else 0,
            "Бот не получает ответы Telegram",
            "Сообщения и нажатия кнопок могут обрабатываться с задержкой.",
            "Telegram снова отвечает на запросы бота",
        )
    if now - started >= 150:
        stale = [] if await redis.exists("starterkit:worker:tick") else ["выгрузка ключей"]
        for job in jobs:
            value = await redis.get(PREFIX + "tick:" + job)
            if now - int(value or 0) >= 150:
                stale.append(JOBS[job])
        if extended():
            job_status = ", ".join(stale) if stale else "выполняются"
            await redis.set(
                HEALTH + "jobs",
                ("Нет отметок — " if stale else "Фоновые задачи — ") + job_status,
                ex=120,
            )
        await alerts.report(
            "worker",
            now,
            now - 150 if stale else 0,
            "Нет подтверждения работы фоновых задач",
            "Проверьте обработчик и расписание.\n" + ", ".join(stale),
            "Фоновые задачи снова выполняются",
        )
    for kind, title, detail, recovery in [
        (
            "gateway",
            "Не удаётся проверить оплату",
            "Проверьте связь с платёжным сервисом. Оплата может отобразиться позже.",
            "Ошибок при последней сверке ожидающих платежей нет",
        ),
        (
            "delay",
            "Ошибка обработки задержки ключа",
            "Проверьте ожидающие подписки и начисление компенсации.",
            "Проверка задержек прошла без ошибок",
        ),
    ]:
        fail = int(await redis.get(PREFIX + "tick:" + kind + "_error") or 0)
        ok = int(await redis.get(PREFIX + "tick:" + kind + "_ok") or 0)
        await alerts.report(
            kind,
            now,
            fail if fail > ok else 0,
            title,
            detail,
            recovery,
            60 if kind == "gateway" else 0,
        )


async def supervise(bot: Bot, owner: int, redis: Redis, engine: AsyncEngine, polling: bool) -> None:
    alerts = Alerts(bot, owner, redis)
    started = int(time.time())
    health = LocalHealth()
    while True:
        try:
            if extended() and not await health.cache(alerts, int(time.time())):
                await asyncio.sleep(30)
                continue
            async with redis.lock(PREFIX + "lock", timeout=120, blocking_timeout=1):
                now = int(time.time())
                await watchdog(alerts, now, started, polling)
                for check in (payments, check_keys):
                    try:
                        async with asyncio.timeout(18):
                            await check(alerts, now, engine)
                    except Exception:
                        logger.warning("Operational database or queue check unavailable")
                await alerts.events(now)
                if extended():
                    await health.check(alerts, engine, now)
        except Exception:
            logger.warning("Operational checks incomplete")
        await asyncio.sleep(30)


class LocalHealth:
    def __init__(self) -> None:
        self.load = Load()
        self.samples: dict[str, dict[str, int]] = {}
        self.redis_since = 0
        self.redis_sent = False
        self.retry = 0

    async def cache(self, alerts: Alerts, now: int) -> bool:
        backend = "SQLite" if isinstance(alerts.redis, LocalState) else "Redis"
        try:
            async with asyncio.timeout(3):
                await alerts.redis.ping()  # type: ignore[misc]
            ok = True
        except Exception:
            ok = False
            self.redis_since = self.redis_since or now
        if ok and self.redis_since and now - self.redis_since >= 60 and extended():
            await record(alerts.redis, "redis", f"{backend} не отвечает", self.redis_since, now)
            self.redis_since = 0
        if ok and not self.redis_sent:
            self.redis_since = self.retry = 0
        if now >= self.retry and (
            (not ok and now - self.redis_since >= 60 and not self.redis_sent)
            or (ok and self.redis_sent)
        ):
            body = (
                (
                    "[[icon:status_check|✅]] Служебная база SQLite снова доступна"
                    if backend == "SQLite"
                    else "[[icon:status_check|✅]] Redis снова доступен"
                )
                if ok
                else f"[[icon:status_warn|⚠️]] Бот не получает ответ от {backend}"
            )
            self.retry = now + 120
            try:
                await alerts.send(body + "\n" + stamp(now))
                self.redis_sent = not ok
                self.retry = 0
                if ok:
                    self.redis_since = 0
            except Exception:
                logger.warning("State store alert delivery unconfirmed")
        return ok

    async def check(self, alerts: Alerts, engine: AsyncEngine, now: int) -> None:
        try:
            async with asyncio.timeout(4), engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            db = True
        except Exception:
            db = False
        backend = "SQLite" if engine.dialect.name == "sqlite" else "PostgreSQL"
        status = "доступна" if backend == "SQLite" else "доступен"
        if not db:
            status = "нет ответа"
        await alerts.redis.set(HEALTH + "db", f"{backend} — {status}", ex=120)
        await alerts.report(
            "postgres",
            now,
            0 if db else now,
            f"{backend} не отвечает",
            "Бот не смог выполнить проверочный запрос.",
            f"{backend} снова отвечает",
            60,
        )
        try:
            host, values = self.load.sample(now, await asyncio.to_thread(resources))
        except (OSError, ValueError, KeyError, IndexError, ZeroDivisionError):
            return
        await alerts.redis.set(HEALTH + "host", host, ex=120)
        for label, value in values.items():
            state = self.samples.setdefault(label, {})
            high = 85 if label == "Память" else 90
            bad = pressure(state, value, high, now)
            if bad is None:
                continue
            await alerts.report(
                "local-" + label,
                now,
                state["start"] if bad else 0,
                f"Сервер бота. {label} — высокая загрузка",
                f"Занято — {value}%\nПорог — {high}% в течение трёх минут.",
                f"Сервер бота. {label} — загрузка снизилась до {value}%",
            )


async def track_alert(
    redis: Redis, name: str, title: str, state: State, now: int, since: int, delay: int
) -> None:
    if extended() and (not since or now - state.since >= delay or state.mid):
        await record(redis, name, title, state.since, 0 if since else now)


async def record(redis: Redis, key: str, title: str, start: int, end: int = 0) -> None:
    # Single writer: the seller bot's sequential operational watchdog.
    try:
        async with asyncio.timeout(1):
            book = json.loads(await redis.get(HISTORY) or "{}")
            before = book.get("active", {}).get(key)
            if key == "redis" and end and not before:
                transition(book, key, title, start)
                before = True
            if (not end and before and before[0] == title) or (end and not before):
                return
            transition(book, key, title, start, end)
            await redis.set(HISTORY, json.dumps(book))
    except Exception:
        logger.warning("Cannot update incident history")
