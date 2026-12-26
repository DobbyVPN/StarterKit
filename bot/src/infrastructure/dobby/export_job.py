import hashlib
import json
import time
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional, Protocol

from loguru import logger
from redis.asyncio import Redis

from .exporter import ExportedUser, UserExporter, key_for, serialize_users
from .health import UPLOAD_ERRORS, sample_event

# A list that would revoke this many keys at once, and more than this share of the last upload,
# is held until the owner confirms. Both must hold, so a small seller never sees it: 2 of 3
# expiring on the same day is normal; 10 of 12 vanishing at once is more likely a bug.
DROP_MIN_KEYS = 10
DROP_SHARE = 0.5

# A failed upload is retried every minute. The owner hears about it once it has failed for this
# long (a short network blip stays quiet), again while it keeps failing, and once it recovers.
OUTAGE_ALERT_AFTER_SECONDS = 5 * 60
OUTAGE_REPEAT_SECONDS = 6 * 3600


@dataclass(frozen=True)
class LastExport:
    keys: frozenset[str]
    exported_at: float


@dataclass(frozen=True)
class Outage:
    """Uploads have failed since `since`; the owner was last told at `alerted_at`."""

    since: float
    alerted_at: Optional[float] = None
    attempts: int = 0


class ExportState(Protocol):
    async def get_last(self) -> Optional[LastExport]: ...

    async def set_last(self, last: LastExport) -> None: ...

    async def get_held(self) -> Optional[str]: ...

    async def set_held(self, digest: Optional[str]) -> None: ...

    async def get_confirmed(self) -> Optional[str]: ...

    async def set_confirmed(self, digest: Optional[str]) -> None: ...

    async def get_outage(self) -> Optional[Outage]: ...

    async def set_outage(self, outage: Optional[Outage]) -> None: ...

    def lock(self) -> AbstractAsyncContextManager[object]: ...


class RedisExportState(ExportState):
    LAST_KEY = "dobby:export:last"
    HELD_KEY = "dobby:export:held"
    CONFIRMED_KEY = "dobby:export:confirmed"
    OUTAGE_KEY = "dobby:export:outage"
    LOCK_KEY = "dobby:export:lock"

    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    async def _get(self, key: str) -> Optional[str]:
        value = await self.redis.get(key)
        return value.decode() if isinstance(value, bytes) else value

    async def _set(self, key: str, value: Optional[str]) -> None:
        if value is None:
            await self.redis.delete(key)
        else:
            await self.redis.set(key, value)

    async def get_last(self) -> Optional[LastExport]:
        raw = await self._get(self.LAST_KEY)
        if not raw:
            return None
        data = json.loads(raw)
        return LastExport(frozenset(data["keys"]), float(data["at"]))

    async def set_last(self, last: LastExport) -> None:
        data = {"keys": sorted(last.keys), "at": last.exported_at}
        await self._set(self.LAST_KEY, json.dumps(data))

    async def get_held(self) -> Optional[str]:
        return await self._get(self.HELD_KEY)

    async def set_held(self, digest: Optional[str]) -> None:
        await self._set(self.HELD_KEY, digest)

    async def get_confirmed(self) -> Optional[str]:
        return await self._get(self.CONFIRMED_KEY)

    async def set_confirmed(self, digest: Optional[str]) -> None:
        await self._set(self.CONFIRMED_KEY, digest)

    async def get_outage(self) -> Optional[Outage]:
        raw = await self._get(self.OUTAGE_KEY)
        if not raw:
            return None
        data = json.loads(raw)
        return Outage(float(data["since"]), data.get("alerted_at"), data.get("attempts", 0))

    async def set_outage(self, outage: Optional[Outage]) -> None:
        value = None
        if outage is not None:
            value = json.dumps(
                {
                    "since": outage.since,
                    "alerted_at": outage.alerted_at,
                    "attempts": outage.attempts,
                }
            )
        await self._set(self.OUTAGE_KEY, value)
        if outage is not None:
            await sample_event(self.redis, UPLOAD_ERRORS, time.time())

    def lock(self) -> AbstractAsyncContextManager[object]:
        return self.redis.lock(self.LOCK_KEY, timeout=120, blocking_timeout=60)


def keys_digest(keys: frozenset[str]) -> str:
    return hashlib.sha256("\n".join(sorted(keys)).encode()).hexdigest()[:16]


def is_large_drop(before: int, removed: int) -> bool:
    return removed >= DROP_MIN_KEYS and removed > before * DROP_SHARE


@dataclass(frozen=True)
class Held:
    """A list the bot did not upload.

    empty_database: the bot has no subscriptions at all, so the empty list comes from a
    reinstall with an empty database, not from subscriptions that ended. It cannot be confirmed.
    """

    digest: str
    removed: int
    before: int
    empty_database: bool


class UserExportJob:
    """Uploads the whole key list when it changed, or when the last upload is too old.

    It runs right after every change and every minute. A failed upload is not recorded, so the
    next run retries it; the minute run also catches changes made outside the backend adapter
    (for example an admin blocking a user).

    When every subscription has ended, the list is empty and is uploaded: the server revokes
    everyone. Like any list, it is held first if it is a large drop.

    Before writing, a large drop is held and the owner is told once (on_hold); the owner may
    confirm it (confirm()). An empty list from a bot with no subscriptions at all (a reinstall
    with an empty database) is never uploaded: the owner is told if keys were uploaded before.
    """

    def __init__(
        self,
        load_users: Callable[[], Awaitable[list[ExportedUser]]],
        exporter: UserExporter,
        state: ExportState,
        force_interval_seconds: int,
        on_hold: Callable[[Held], Awaitable[None]],
        has_history: Optional[Callable[[], Awaitable[bool]]] = None,
        on_outage: Optional[Callable[[int], Awaitable[None]]] = None,
        on_recovered: Optional[Callable[[int], Awaitable[None]]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.load_users = load_users
        self.exporter = exporter
        self.state = state
        self.force_interval_seconds = force_interval_seconds
        self.on_hold = on_hold
        self.has_history = has_history
        self.on_outage = on_outage
        self.on_recovered = on_recovered
        self.clock = clock

    async def run(self, force: bool = False) -> bool:
        async with self.state.lock():
            keys = frozenset(key_for(user.id) for user in await self.load_users())
            # No keys and no subscriptions at all: an empty database, not users who ended.
            empty_database = not keys and not (self.has_history and await self.has_history())
            last = await self.state.get_last()
            now = self.clock()

            if last is not None and keys == last.keys:
                fresh = now - last.exported_at < self.force_interval_seconds
                if fresh and not force:
                    return False
            elif await self._hold(keys, last, empty_database):
                return False

            try:
                await self.exporter.export(serialize_users(sorted(keys)))
            except Exception as error:
                # Not raised: the task would report every failed minute as a bot error.
                await self._upload_failed(error, now)
                return False
            await self._upload_succeeded(now)
            await self.state.set_last(LastExport(keys, now))
            await self.state.set_held(None)
            await self.state.set_confirmed(None)
            logger.info(f"Uploaded {len(keys)} keys")
            return True

    async def _upload_failed(self, error: Exception, now: float) -> None:
        """Not recorded as uploaded, so the next run retries. The owner is told rarely."""
        outage = await self.state.get_outage() or Outage(since=now)
        outage = Outage(outage.since, outage.alerted_at, outage.attempts + 1)
        logger.warning("Key list upload failed")
        last_told = outage.alerted_at
        due = (
            now - outage.since >= OUTAGE_ALERT_AFTER_SECONDS
            if last_told is None
            else now - last_told >= OUTAGE_REPEAT_SECONDS
        )
        if due and self.on_outage:
            outage = Outage(outage.since, alerted_at=now, attempts=outage.attempts)
            await self.on_outage(int((now - outage.since) // 60))
        await self.state.set_outage(outage)

    async def _upload_succeeded(self, now: float) -> None:
        outage = await self.state.get_outage()
        if outage is None:
            return
        await self.state.set_outage(None)
        logger.info("Key list upload works again")
        if outage.alerted_at is not None and self.on_recovered:
            await self.on_recovered(int((now - outage.since) // 60))

    async def _hold(
        self, keys: frozenset[str], last: Optional[LastExport], empty_database: bool
    ) -> bool:
        """True when this list must not be uploaded. The owner is told once per list."""
        before = len(last.keys) if last else 0
        removed = len(last.keys - keys) if last else 0
        digest = keys_digest(keys)

        if not empty_database:
            if not is_large_drop(before, removed) or await self.state.get_confirmed() == digest:
                return False
        elif before == 0:
            return True  # A fresh install with no users yet: nothing to upload, nothing to say.

        if await self.state.get_held() != digest:
            logger.warning(f"Key list held: {len(keys)} keys, {removed} of {before} removed")
            await self.state.set_held(digest)
            await self.on_hold(Held(digest, removed, before, empty_database=empty_database))
        return True

    async def confirm(self, digest: str) -> bool:
        """The owner allows a held large drop. True if it is still the list being held."""
        async with self.state.lock():
            if await self.state.get_held() != digest:
                return False
            await self.state.set_confirmed(digest)
            return True
