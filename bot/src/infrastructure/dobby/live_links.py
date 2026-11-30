"""A key is given to the user only once its subscription link opens.

After the key list goes to the VPN server, the server makes new keys work within seconds.
The bot checks each new link and marks it live; until then the user sees "the key will appear
in a couple of minutes". If a link is still not open after a few minutes, the owner is told,
with the reason the server reported.
"""

import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional, Protocol, Sequence
from uuid import UUID

import aiohttp
from loguru import logger
from redis.asyncio import Redis

from .exporter import ExportedUser, UserExporter
from .links import SubscriptionLinkProvider, is_key_issued

ALERT_AFTER_SECONDS = 300
PROBE_TIMEOUT_SECONDS = 5


class LiveLinkStore(Protocol):
    async def live(self) -> set[str]: ...

    async def is_live(self, url: str) -> bool: ...

    async def set_live(self, urls: set[str]) -> None: ...

    async def pending_since(self) -> dict[str, float]: ...

    async def set_pending_since(self, pending: dict[str, float]) -> None: ...

    async def alerted(self) -> bool: ...

    async def set_alerted(self, value: bool) -> None: ...


class RedisLiveLinks(LiveLinkStore):
    LIVE = "dobby:links:live"
    PENDING = "dobby:links:pending"
    ALERTED = "dobby:links:alerted"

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


class LinkWatcher:
    def __init__(
        self,
        store: LiveLinkStore,
        probe: LinkProbe,
        links: SubscriptionLinkProvider,
        exporter: UserExporter,
        on_live: Callable[[UUID], Awaitable[None]],
        on_stuck: Callable[[int, Optional[str]], Awaitable[None]],
        alert_after_seconds: int = ALERT_AFTER_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.probe = probe
        self.links = links
        self.exporter = exporter
        self.on_live = on_live
        self.on_stuck = on_stuck
        self.alert_after_seconds = alert_after_seconds
        self.clock = clock

    async def run(self, active: Sequence[ExportedUser]) -> WatchResult:
        """One pass: probe the active links not yet live, forget links no longer active."""
        result = WatchResult()
        urls = {user.id: self.links.url_for(user.id) for user in active}
        active_urls = {url for url in urls.values() if is_key_issued(url)}

        live = await self.store.live() & active_urls
        pending = {u: t for u, t in (await self.store.pending_since()).items() if u in active_urls}
        now = self.clock()

        for login, url in urls.items():
            if url not in active_urls or url in live:
                continue
            if await self.probe.opens(url):
                live.add(url)
                pending.pop(url, None)
                result.newly_live.append(login)
            else:
                pending.setdefault(url, now)

        # Store first: a failed notification must not make the link "not live" again.
        await self.store.set_live(live)
        await self.store.set_pending_since(pending)
        for login in result.newly_live:
            try:
                await self.on_live(login)
            except Exception as e:
                logger.warning(f"Failed to tell the user their key is ready: {e}")

        result.pending = len(pending)
        stuck = [url for url, since in pending.items() if now - since >= self.alert_after_seconds]
        if stuck and not await self.store.alerted():
            reason = await self.exporter.read_status()
            logger.warning(f"{len(stuck)} subscription links still do not open")
            await self.on_stuck(len(stuck), reason)
            await self.store.set_alerted(True)
            result.alerted = True
        elif not stuck and await self.store.alerted():
            await self.store.set_alerted(False)
        return result


async def key_ready(url: Optional[str], store: LiveLinkStore) -> bool:
    """Show the key to the user: a real link that has been seen open."""
    return is_key_issued(url) and await store.is_live(url or "")
