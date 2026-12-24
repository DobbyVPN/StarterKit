import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator
from uuid import UUID

from src.infrastructure.dobby.exporter import ExportedUser
from src.infrastructure.dobby.links import TemplateLinkProvider
from src.infrastructure.dobby.live_links import LinkWatcher, LiveLinkStore, key_ready

LINKS = TemplateLinkProvider("https://sub.example.com/keys/{id}/dobby.toml")
A, B = UUID(int=1), UUID(int=2)


class MemoryStore(LiveLinkStore):
    def __init__(self) -> None:
        self._live: set[str] = set()
        self._pending: dict[str, float] = {}
        self._alerted = False
        self._lock = asyncio.Lock()

    async def live(self) -> set[str]:
        return set(self._live)

    async def is_live(self, url: str) -> bool:
        return url in self._live

    async def set_live(self, urls: set[str]) -> None:
        self._live = set(urls)

    async def pending_since(self) -> dict[str, float]:
        return dict(self._pending)

    async def set_pending_since(self, pending: dict[str, float]) -> None:
        self._pending = dict(pending)

    async def alerted(self) -> bool:
        return self._alerted

    async def set_alerted(self, value: bool) -> None:
        self._alerted = value

    @asynccontextmanager
    async def lock(self) -> AsyncIterator[object]:
        async with self._lock:
            yield object()


class Server:
    """Which links the VPN server already serves. It writes nothing back to the bot."""

    def __init__(self) -> None:
        self.serving: set[str] = set()

    async def opens(self, url: str) -> bool:
        return url in self.serving


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make(server: Server, clock: Clock) -> tuple[LinkWatcher, MemoryStore, list, list]:
    store = MemoryStore()
    ready: list[UUID] = []
    alerts: list[int] = []

    async def on_live(login: UUID, credited: bool) -> None:
        ready.append(login)

    async def on_stuck(count: int) -> None:
        alerts.append(count)

    watcher = LinkWatcher(store, server, LINKS, on_live, on_stuck, clock=clock)
    return watcher, store, ready, alerts


async def test_key_is_given_only_once_the_link_opens() -> None:
    server, clock = Server(), Clock()
    watcher, store, ready, _ = make(server, clock)
    url = LINKS.url_for(A)

    await watcher.run([ExportedUser(A)])
    assert ready == []
    assert not await key_ready(url, store)

    server.serving.add(url)
    await watcher.run([ExportedUser(A)])
    assert ready == [A]
    assert await key_ready(url, store)

    # Already live: the user is not told twice.
    await watcher.run([ExportedUser(A)])
    assert ready == [A]


async def test_ended_subscription_is_no_longer_live() -> None:
    server, clock = Server(), Clock()
    watcher, store, _, _ = make(server, clock)
    server.serving.add(LINKS.url_for(A))
    await watcher.run([ExportedUser(A)])

    await watcher.run([])
    assert not await key_ready(LINKS.url_for(A), store)


async def test_owner_is_told_once_when_links_do_not_open_for_a_minute() -> None:
    server, clock = Server(), Clock()
    watcher, _, _, alerts = make(server, clock)
    active = [ExportedUser(A), ExportedUser(B)]

    await watcher.run(active)
    clock.now += 59
    await watcher.run(active)
    assert alerts == []

    clock.now += 1
    await watcher.run(active)
    assert alerts == [2]

    clock.now += 600
    await watcher.run(active)
    assert len(alerts) == 1

    # Once links open again the alert resets, and a later problem is reported again.
    server.serving |= {LINKS.url_for(A), LINKS.url_for(B)}
    await watcher.run(active)
    third = UUID(int=3)
    await watcher.run([*active, ExportedUser(third)])
    clock.now += 60
    await watcher.run([*active, ExportedUser(third)])
    assert len(alerts) == 2


async def test_placeholder_links_are_never_probed() -> None:
    clock = Clock()
    store = MemoryStore()
    probed: list[str] = []

    class Probe:
        async def opens(self, url: str) -> bool:
            probed.append(url)
            return True

    async def nothing(*args: object) -> None: ...

    links = TemplateLinkProvider("https://sub.example.invalid/{id}")
    watcher = LinkWatcher(store, Probe(), links, nothing, nothing, clock=clock)
    await watcher.run([ExportedUser(A)])
    assert probed == []


async def test_overlapping_passes_tell_the_user_once() -> None:
    # The fast and the per-minute passes may run at the same time.
    server, clock = Server(), Clock()
    watcher, _, ready, _ = make(server, clock)
    server.serving.add(LINKS.url_for(A))
    await asyncio.gather(watcher.run([ExportedUser(A)]), watcher.run([ExportedUser(A)]))
    assert ready == [A]


async def test_links_that_hang_do_not_hold_up_the_ones_that_open() -> None:
    clock = Clock()
    store = MemoryStore()
    ready: list[UUID] = []
    logins = [UUID(int=i) for i in range(1, 21)]
    working = LINKS.url_for(logins[-1])

    class SlowProbe:
        async def opens(self, url: str) -> bool:
            if url == working:
                return True
            await asyncio.sleep(0.2)  # a probe that times out
            return False

    async def on_live(login: UUID, credited: bool) -> None:
        ready.append(login)

    async def nothing(*args: object) -> None: ...

    watcher = LinkWatcher(store, SlowProbe(), LINKS, on_live, nothing, clock=clock)
    started = asyncio.get_running_loop().time()
    await watcher.run([ExportedUser(login) for login in logins])
    took = asyncio.get_running_loop().time() - started
    assert ready == [logins[-1]]
    assert took < 1.0  # 19 hanging probes, 10 at a time: two rounds, not 19 in a row


async def test_delay_only_for_pending_and_retry_on_failed_commit() -> None:
    server, clock = Server(), Clock()
    watcher, store, ready, _ = make(server, clock)
    calls = []

    async def delay(login: UUID, elapsed: float, opened: bool) -> bool:
        calls.append((login, elapsed, opened))
        if len(calls) == 2:
            raise RuntimeError
        return opened

    watcher.on_wait = delay
    active = [ExportedUser(A)]
    await watcher.run(active)
    clock.now += 119
    await watcher.run(active)
    assert not calls
    clock.now += 1
    await watcher.run(active)
    assert calls == [(A, 120, False)]
    clock.now += 480
    server.serving.add(LINKS.url_for(A))
    await watcher.run(active)
    assert ready == [] and await store.pending_since()
    await watcher.run(active)
    await watcher.run(active)
    assert calls[1:] == [(A, 600, True)] * 2
    assert ready == [A]
