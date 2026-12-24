"""Small operational signals. Never retain recipient IDs, addresses or exception text."""

import os
import time

from loguru import logger
from redis.asyncio import Redis

PREFIX = "starterkit:ops:"


def enabled() -> bool:
    return os.getenv("DOBBY_OPERATIONS_ALERTS") == "1"


async def signal(redis: Redis, name: str, *, failure: bool = False) -> None:
    if not enabled():
        return
    try:
        if failure:
            await redis.incr(PREFIX + "count:" + name)
        else:
            await redis.set(PREFIX + "tick:" + name, int(time.time()))
    except Exception:
        logger.warning("Operational signal unavailable")
