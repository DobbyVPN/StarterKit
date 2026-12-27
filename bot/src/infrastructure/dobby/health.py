"""Local seller-side measurements. No infrastructure credentials or remote probes."""

import asyncio
import json
import os
import shutil
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from loguru import logger
from redis.asyncio import Redis

from .signals import PREFIX

HEALTH = PREFIX + "health:"
READY = HEALTH + "ready"
UPLOAD_ERRORS = HEALTH + "upload_errors"


def extended() -> bool:
    return os.getenv("DOBBY_MONITOR_HEALTH") == "1" and os.getenv("DOBBY_MONITOR_ENABLED") == "1"


async def ready_sample(redis: Redis, created: datetime | None, ready: float) -> None:
    if not extended() or not created:
        return
    elapsed = round(ready - created.timestamp())
    if elapsed >= 0:
        await sample_event(redis, READY, ready, elapsed)


async def sample_event(redis: Redis, key: str, at: float, value: int = 1) -> None:
    if not extended():
        return
    try:
        async with asyncio.timeout(1), redis.pipeline(transaction=True) as pipe:
            pipe.zremrangebyscore(key, "-inf", at - 86400)
            pipe.zadd(key, {f"{value}:{uuid4().hex}": at})
            pipe.expire(key, 86400)
            await pipe.execute()
    except Exception:
        logger.warning("Key statistics unavailable")


async def key_stats(redis: Redis, now: int) -> str:
    errors = await redis.zcount(UPLOAD_ERRORS, f"({now - 86400}", now)
    timings = await redis.zrangebyscore(READY, f"({now - 86400}", now)
    seconds = [int((v.decode() if isinstance(v, bytes) else v).split(":")[0]) for v in timings]
    avg = (
        f"{sum(seconds) / len(seconds):.1f} с ({len(seconds)})".replace(".", ",")
        if seconds
        else "нет замеров"
    )
    names = ("key_ok", "key", "notice", "admin", "reminder")
    accepted, failed, *other = [
        int(v or 0) for v in await redis.mget([PREFIX + "count:" + k for k in names])
    ]
    return (
        f"Ошибок выгрузки за сутки — {errors}\n"
        f"До готовности за сутки в среднем — {avg}\n"
        f"Сообщения с ключом с начала учёта\nTelegram принял — {accepted}\n"
        f"Без подтверждения — {failed}\nДругие уведомления без подтверждения — {sum(other)}"
    )


MIB = 1024**2
MEMORY_REPORT = Path("/run/starterkit-memory/usage.json")
LABELS = {
    "bot": "Бот",
    "probe": "Мониторинг VPN",
    "jobs": "Фоновые задачи",
    "postgres": "PostgreSQL",
    "redis": "Redis",
    "receipts": "Сервис чеков",
    "other": "Другие контейнеры",
}


def mib(amount: int) -> str:
    if 0 < amount < MIB:
        return "<1 МиБ"
    return f"{round(amount / MIB)} МиБ"


def gib(amount: int) -> str:
    return f"{amount / (1024 * MIB):.2f}".replace(".", ",")


def breakdown(raw: str, now: int, used: int) -> str:
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"at", "bytes"}:
        raise ValueError
    at = data["at"]
    amounts = data["bytes"]
    if type(at) is not int or not 0 <= now - at <= 90:
        raise ValueError
    if not isinstance(amounts, dict) or "bot" not in amounts or amounts.keys() - LABELS.keys():
        raise ValueError
    if any(type(n) is not int or not 0 <= n < 2**63 for n in amounts.values()):
        raise ValueError
    lines = [f"{label} — {mib(amounts[key])}" for key, label in LABELS.items() if key in amounts]
    remainder = used - sum(amounts.values())
    if remainder >= 0:
        lines.append(f"Система и прочее (оценка) — {mib(remainder)}")
    else:
        lines.append("Сумма может отличаться из-за учёта кеша.")
    return "\n".join(lines)


def memory_details(used: int) -> str:
    if os.getenv("DOBBY_SERVICE_MEMORY") != "1":
        return ""
    try:
        with MEMORY_REPORT.open("rb") as source:
            raw = source.read(1025)
        if len(raw) > 1024:
            raise ValueError
        body = breakdown(raw.decode(), int(time.time()), used)
    except (OSError, ValueError, RecursionError):
        body = "Нет свежих данных"
    return "\n\nПамять по сервисам\n" + body + "\n"


@dataclass(frozen=True)
class Resources:
    ticks: int
    idle: int
    memory_used: int
    memory_total: int
    disk_used: int
    disk_total: int
    disk_free: int
    details: str = ""


def resources() -> Resources:
    fields = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
    mem = {
        p[0]: int(p[1]) * 1024
        for line in Path("/proc/meminfo").read_text().splitlines()
        if (p := line.split())[0] in ("MemTotal:", "MemAvailable:")
    }
    disk = shutil.disk_usage("/opt/remnashop/data")
    used = mem["MemTotal:"] - mem["MemAvailable:"]
    return Resources(
        sum(fields),
        fields[3] + fields[4],
        used,
        mem["MemTotal:"],
        disk.used,
        disk.total,
        disk.free,
        memory_details(used),
    )


@dataclass
class Load:
    previous: tuple[int, int, int] | None = None

    def sample(self, now: int, values: Resources) -> tuple[str, dict[str, int]]:
        total, idle = values.ticks, values.idle
        ram = round(100 * values.memory_used / values.memory_total)
        disk = round(100 * values.disk_used / values.disk_total)
        prev = self.previous
        self.previous = (total, idle, now)
        # Keep alerting on space unavailable to the bot, including reserved blocks.
        points = {"Память": ram, "Диск": round(100 * (1 - values.disk_free / values.disk_total))}
        cpu = "нет замера"
        if (
            prev
            and 0 < now - prev[2] <= 120
            and total > prev[0]
            and 0 <= idle - prev[1] <= total - prev[0]
        ):
            points["Процессор"] = round(100 * (1 - (idle - prev[1]) / (total - prev[0])))
            cpu = f"{points['Процессор']}%"
        return (
            f"Загрузка процессора — {cpu}\n"
            f"ОЗУ — занято {gib(values.memory_used)} из {gib(values.memory_total)} ГиБ ({ram}%)\n"
            f"Диск — занято {gib(values.disk_used)} из {gib(values.disk_total)} ГиБ ({disk}%)\n"
            f"Доступно на диске — {gib(values.disk_free)} ГиБ{values.details}",
            points,
        )


def pressure(state: dict[str, int], value: int, high: int, now: int) -> bool | None:
    if now - state.get("at", now) > 90:
        state.clear()
    state["at"] = now
    if value >= high:
        state.pop("good", None)
        if now - state.setdefault("start", now) >= 180:
            return True
    else:
        state.pop("start", None)
        state["good"] = state.get("good", 0) + 1 if value <= high - 5 else 0
        if state["good"] >= 2:
            return False
    return None


def uploaded_pending(
    keys: frozenset[str],
    template: str,
    pending: dict[str, float],
    uploaded: float,
    checked: int,
    now: int,
) -> int:
    if checked <= uploaded or not 0 <= now - checked < 150:
        return 0
    return sum(
        1
        for key in keys
        if (since := pending.get(template.replace("{id}", key))) is not None
        and checked - max(uploaded, since) >= 120
    )


async def dashboard(redis: Redis) -> str:
    fields = ("keys", "delivery", "renew", "host", "jobs", "db")
    values = await redis.mget([HEALTH + f for f in fields])
    data = {
        name: (v.decode() if isinstance(v, bytes) else v)
        for name, v in zip(fields, values, strict=True)
    }
    return "\n".join(
        [
            "",
            "Выдача ключей",
            data["keys"] or "Очередь — нет свежих данных",
            data["delivery"] or "Доставка — нет данных",
            data["renew"] or "Продления — нет данных",
            "",
            "Вся VDS с ботом",
            data["host"] or "Ресурсы — нет данных",
            data["db"] or "База данных — нет данных",
            "Хранилище SQLite — доступно"
            if os.getenv("DATABASE_SQLITE_PATH")
            else "Redis — доступен",
            data["jobs"] or "Фоновые задачи — нет данных",
        ]
    )
