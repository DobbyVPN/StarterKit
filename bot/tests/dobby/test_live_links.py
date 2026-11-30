from typing import Optional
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


class Server:
    """Which links the VPN server already serves, and what it says about the list."""

    def __init__(self) -> None:
        self.serving: set[str] = set()
        self.status: Optional[str] = None

    async def opens(self, url: str) -> bool:
        return url in self.serving

    async def export(self, content: bytes) -> None: ...

    async def read_status(self) -> Optional[str]:
        return self.status


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make(server: Server, clock: Clock) -> tuple[LinkWatcher, MemoryStore, list, list]:
    store = MemoryStore()
    ready: list[UUID] = []
    alerts: list[tuple[int, Optional[str]]] = []

    async def on_live(login: UUID) -> None:
        ready.append(login)

    async def on_stuck(count: int, reason: Optional[str]) -> None:
        alerts.append((count, reason))

    watcher = LinkWatcher(store, server, LINKS, server, on_live, on_stuck, clock=clock)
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


async def test_owner_is_told_once_when_links_do_not_open_for_5_minutes() -> None:
    server, clock = Server(), Clock()
    server.status = '{"applied": false, "reason": "most keys disappeared"}'
    watcher, _, _, alerts = make(server, clock)
    active = [ExportedUser(A), ExportedUser(B)]

    await watcher.run(active)
    clock.now += 299
    await watcher.run(active)
    assert alerts == []

    clock.now += 1
    await watcher.run(active)
    assert alerts == [(2, server.status)]

    clock.now += 600
    await watcher.run(active)
    assert len(alerts) == 1

    # Once links open again the alert resets, and a later problem is reported again.
    server.serving |= {LINKS.url_for(A), LINKS.url_for(B)}
    await watcher.run(active)
    third = UUID(int=3)
    await watcher.run([*active, ExportedUser(third)])
    clock.now += 300
    await watcher.run([*active, ExportedUser(third)])
    assert len(alerts) == 2


async def test_placeholder_links_are_never_probed() -> None:
    server, clock = Server(), Clock()
    store = MemoryStore()
    probed: list[str] = []

    class Probe:
        async def opens(self, url: str) -> bool:
            probed.append(url)
            return True

    async def nothing(*args: object) -> None: ...

    links = TemplateLinkProvider("https://sub.example.invalid/{id}")
    watcher = LinkWatcher(store, Probe(), links, server, nothing, nothing, clock=clock)
    await watcher.run([ExportedUser(A)])
    assert probed == []
