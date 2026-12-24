"""A key is given to the user only once its subscription link opens.

After the key list goes to the VPN server, the server makes new keys work within seconds.
The bot checks each new link and marks it live; until then the user sees "the key will appear
in a couple of minutes". If a link is still not open after a minute, the owner is told that
key sync is not working and to contact the team that runs the VPN server.
"""

import asyncio
import time
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional, Protocol, Sequence
from uuid import UUID

import aiohttp
from loguru import logger
from redis.asyncio import Redis

from .exporter import ExportedUser
from .key_delay import WARN_SECONDS
from .links import SubscriptionLinkProvider, is_key_issued

# The server must make a new key work within a minute (agreed 27.11).
ALERT_AFTER_SECONDS = 60
PROBE_TIMEOUT_SECONDS = 5
# Links probed at once: links that time out must not hold up the ones that already open.
PROBE_CONCURRENCY = 10


class LiveLinkStore(Protocol):
    async def live(self) -> set[str]: ...

    async def is_live(self, url: str) -> bool: ...

    async def set_live(self, urls: set[str]) -> None: ...

    async def pending_since(self) -> dict[str, float]: ...

    async def set_pending_since(self, pending: dict[str, float]) -> None: ...

    async def alerted(self) -> bool: ...

    async def set_alerted(self, value: bool) -> None: ...

    def lock(self) -> AbstractAsyncContextManager[object]:
        """One pass at a time: the fast and the per-minute passes share this state."""
        ...


class RedisLiveLinks(LiveLinkStore):
    LIVE = "dobby:links:live"
    PENDING = "dobby:links:pending"
    ALERTED = "dobby:links:alerted"
    LOCK = "dobby:links:lock"

    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    @staticmethod
    def _str(value: object) -> str:
        return value.decode() if isinstance(value, bytes) else str(value)

    async def live(self) -> set[str]:
        return {self._str(v) for v in await self.redis.smembers(self.LIVE)}  # type: ignore[misc]

    async def is_live(self, url: str) -> bool:
        return bool(await self.redis.sismember(self.LIVE, url))  # type: ignore[misc]

    async def set_live(self, urls: set[str]) -> None:
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.delete(self.LIVE)
            if urls:
                pipe.sadd(self.LIVE, *urls)
            await pipe.execute()

    async def pending_since(self) -> dict[str, float]:
        raw = await self.redis.hgetall(self.PENDING)  # type: ignore[misc]
        return {self._str(k): float(self._str(v)) for k, v in raw.items()}

    async def set_pending_since(self, pending: dict[str, float]) -> None:
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.delete(self.PENDING)
            if pending:
                pipe.hset(self.PENDING, mapping={k: str(v) for k, v in pending.items()})
            await pipe.execute()

    async def alerted(self) -> bool:
        return bool(await self.redis.exists(self.ALERTED))

    async def set_alerted(self, value: bool) -> None:
        if value:
            await self.redis.set(self.ALERTED, "1")
        else:
            await self.redis.delete(self.ALERTED)

    def lock(self) -> AbstractAsyncContextManager[object]:
        # A pass takes seconds (at most PROBE_TIMEOUT_SECONDS per round of probes); wait for
        # the other one rather than skip, so the fast chain never stops early.
        return self.redis.lock(self.LOCK, timeout=120, blocking_timeout=60)


class LinkProbe(Protocol):
    async def opens(self, url: str) -> bool: ...


class HttpLinkProbe(LinkProbe):
    """The link opens: the server answers 200. Any error or other status means not yet."""

    async def opens(self, url: str) -> bool:
        timeout = aiohttp.ClientTimeout(total=PROBE_TIMEOUT_SECONDS)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, allow_redirects=False) as response:
                    return response.status == 200
        except (aiohttp.ClientError, TimeoutError):
            return False


@dataclass
class WatchResult:
    newly_live: list[UUID] = field(default_factory=list)
    pending: int = 0
    alerted: bool = False
    delay_errors: int = 0


class LinkWatcher:
    def __init__(
        self,
        store: LiveLinkStore,
        probe: LinkProbe,
        links: SubscriptionLinkProvider,
        on_live: Callable[[UUID, bool], Awaitable[None]],
        on_stuck: Callable[[int], Awaitable[None]],
        alert_after_seconds: int = ALERT_AFTER_SECONDS,
        clock: Callable[[], float] = time.time,
        on_wait: Optional[Callable[[UUID, float, bool], Awaitable[bool]]] = None,
    ) -> None:
        self.store = store
        self.probe = probe
        self.links = links
        self.on_live = on_live
        self.on_stuck = on_stuck
        self.alert_after_seconds = alert_after_seconds
        self.clock = clock
        self.on_wait = on_wait

    async def run(self, active: Sequence[ExportedUser]) -> WatchResult:
        """One pass: probe the active links not yet live, forget links no longer active."""
        async with self.store.lock():
            return await self._run(active)

    async def _run(self, active: Sequence[ExportedUser]) -> WatchResult:
        result = WatchResult()
        urls = {user.id: self.links.url_for(user.id) for user in active}
        active_urls = {url for url in urls.values() if is_key_issued(url)}

        live = await self.store.live() & active_urls
        pending = {u: t for u, t in (await self.store.pending_since()).items() if u in active_urls}
        now = self.clock()

        to_probe = [(login, url) for login, url in urls.items() if url in active_urls - live]
        limit = asyncio.Semaphore(PROBE_CONCURRENCY)

        async def probe(url: str) -> bool:
            async with limit:
                return await self.probe.opens(url)

        opened = await asyncio.gather(*(probe(url) for _, url in to_probe))
        credited: set[UUID] = set()
        for (login, url), is_open in zip(to_probe, opened):
            elapsed = now - pending.get(url, now)
            if self.on_wait and elapsed >= WARN_SECONDS:
                try:
                    if await self.on_wait(login, elapsed, is_open):
                        credited.add(login)
                except Exception:
                    result.delay_errors += 1
                    logger.warning("Key delay processing failed, will retry next pass")
                    continue
            if is_open:
                live.add(url)
                pending.pop(url, None)
                result.newly_live.append(login)
            else:
                pending.setdefault(url, now)

        # Store first: a failed notification must not make the link "not live" again.
        await self.store.set_live(live)
        await self.store.set_pending_since(pending)
        await self._notify_ready(result, credited)
        result.pending = len(pending)
        stuck = [url for url, since in pending.items() if now - since >= self.alert_after_seconds]
        if stuck and not await self.store.alerted():
            logger.warning(f"{len(stuck)} subscription links still do not open")
            await self.on_stuck(len(stuck))
            await self.store.set_alerted(True)
            result.alerted = True
        elif not stuck and await self.store.alerted():
            await self.store.set_alerted(False)
        return result

    async def _notify_ready(self, result: WatchResult, credited: set[UUID]) -> None:
        for login in result.newly_live:
            try:
                await self.on_live(login, login in credited)
            except Exception:
                logger.warning("Failed to tell the user their key is ready")


async def key_ready(url: Optional[str], store: LiveLinkStore) -> bool:
    """Show the key to the user: a real link that has been seen open."""
    return is_key_issued(url) and await store.is_live(url or "")
