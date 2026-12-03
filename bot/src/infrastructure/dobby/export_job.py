import hashlib
import json
import time
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional, Protocol

from loguru import logger
from redis.asyncio import Redis

from .exporter import ExportedUser, UserExporter, key_for, serialize_users

# A list that would revoke this many keys at once, and more than this share of the last upload,
# is held until the owner confirms. Both must hold, so a small seller never sees it: 2 of 3
# expiring on the same day is normal; 10 of 12 vanishing at once is more likely a bug.
DROP_MIN_KEYS = 10
DROP_SHARE = 0.5


@dataclass(frozen=True)
class LastExport:
    keys: frozenset[str]
    generation: int
    exported_at: float


class ExportState(Protocol):
    async def get_last(self) -> Optional[LastExport]: ...

    async def set_last(self, last: LastExport) -> None: ...

    async def get_held(self) -> Optional[str]: ...

    async def set_held(self, digest: Optional[str]) -> None: ...

    async def get_confirmed(self) -> Optional[str]: ...

    async def set_confirmed(self, digest: Optional[str]) -> None: ...

    def lock(self) -> AbstractAsyncContextManager[object]: ...


class RedisExportState(ExportState):
    LAST_KEY = "dobby:export:last"
    HELD_KEY = "dobby:export:held"
    CONFIRMED_KEY = "dobby:export:confirmed"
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
        return LastExport(frozenset(data["keys"]), int(data["generation"]), float(data["at"]))

    async def set_last(self, last: LastExport) -> None:
        data = {"keys": sorted(last.keys), "generation": last.generation, "at": last.exported_at}
        await self._set(self.LAST_KEY, json.dumps(data))

    async def get_held(self) -> Optional[str]:
        return await self._get(self.HELD_KEY)

    async def set_held(self, digest: Optional[str]) -> None:
        await self._set(self.HELD_KEY, digest)

    async def get_confirmed(self) -> Optional[str]:
        return await self._get(self.CONFIRMED_KEY)

    async def set_confirmed(self, digest: Optional[str]) -> None:
        await self._set(self.CONFIRMED_KEY, digest)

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

    generation is the time of the last change of the key set (unix seconds), never smaller than
    the one before. A forced rewrite of an unchanged set keeps it, so the server sees an
    identical repeat. Time, not a counter: after a reinstall the bot starts from the clock, not
    from 1, so the server does not reject its files as older.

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
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.load_users = load_users
        self.exporter = exporter
        self.state = state
        self.force_interval_seconds = force_interval_seconds
        self.on_hold = on_hold
        self.has_history = has_history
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
                generation = last.generation
            else:
                if await self._hold(keys, last, empty_database):
                    return False
                generation = max(int(now), last.generation + 1 if last else 0)

            await self.exporter.export(serialize_users(sorted(keys), generation))
            await self.state.set_last(LastExport(keys, generation, now))
            await self.state.set_held(None)
            await self.state.set_confirmed(None)
            logger.info(f"Uploaded {len(keys)} keys, generation {generation}")
            return True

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
