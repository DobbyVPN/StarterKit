"""Local seller-side measurements. No infrastructure credentials or remote probes."""

import asyncio
import os
import shutil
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


def resources() -> tuple[int, int, int, float, int]:
    fields = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
    mem = {
        p[0]: int(p[1])
        for line in Path("/proc/meminfo").read_text().splitlines()
        if (p := line.split())[0] in ("MemTotal:", "MemAvailable:")
    }
    disk = shutil.disk_usage("/opt/remnashop/data")
    return (
        sum(fields),
        fields[3] + fields[4],
        round(100 * (1 - mem["MemAvailable:"] / mem["MemTotal:"])),
        disk.free / 2**30,
        round(100 * (1 - disk.free / disk.total)),
    )


@dataclass
class Load:
    previous: tuple[int, int, int] | None = None

    def sample(
        self, now: int, values: tuple[int, int, int, float, int]
    ) -> tuple[str, dict[str, int]]:
        total, idle, ram, free, disk = values
        prev = self.previous
        self.previous = (total, idle, now)
        points = {"Память": ram, "Диск": disk}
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
            f"Процессор — {cpu}\nПамять занята — {ram}%\nСвободно на диске — {free:.1f} ГиБ",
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
            "Сервер бота",
            data["host"] or "Ресурсы — нет данных",
            data["db"] or "PostgreSQL — нет данных",
            "Redis — доступен",
            data["jobs"] or "Фоновые задачи — нет данных",
        ]
    )
