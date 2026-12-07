from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional
from uuid import UUID

import yaml

from src.infrastructure.dobby.export_job import (
    Held,
    LastExport,
    Outage,
    RedisExportState,
    UserExportJob,
)
from src.infrastructure.dobby.exporter import ExportedUser


class MemoryState:
    def __init__(self) -> None:
        self.last: Optional[LastExport] = None
        self.held: Optional[str] = None
        self.confirmed: Optional[str] = None
        self.outage: Optional[Outage] = None

    async def get_last(self) -> Optional[LastExport]:
        return self.last

    async def set_last(self, last: LastExport) -> None:
        self.last = last

    async def get_held(self) -> Optional[str]:
        return self.held

    async def set_held(self, digest: Optional[str]) -> None:
        self.held = digest

    async def get_confirmed(self) -> Optional[str]:
        return self.confirmed

    async def set_confirmed(self, digest: Optional[str]) -> None:
        self.confirmed = digest

    async def get_outage(self) -> Optional[Outage]:
        return self.outage

    async def set_outage(self, outage: Optional[Outage]) -> None:
        self.outage = outage

    @asynccontextmanager
    async def lock(self) -> AsyncIterator[object]:
        yield object()


class MemoryExporter:
    def __init__(self) -> None:
        self.files: list[dict[str, Any]] = []
        self.fail = False

    async def export(self, content: bytes) -> None:
        if self.fail:
            raise ConnectionError("sftp down")
        self.files.append(yaml.safe_load(content))


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class Rig:
    def __init__(
        self, count: int, state: Optional[MemoryState] = None, history: bool = True
    ) -> None:
        self.users = [ExportedUser(id=UUID(int=i)) for i in range(1, count + 1)]
        self.exporter, self.clock = MemoryExporter(), Clock()
        self.state = state or MemoryState()
        self.held: list[Held] = []
        self.told: list[str] = []

        async def load() -> list[ExportedUser]:
            return list(self.users)

        async def on_hold(held: Held) -> None:
            self.held.append(held)

        async def has_history() -> bool:
            return history

        async def on_outage(minutes: int) -> None:
            self.told.append(f"failing {minutes}")

        async def on_recovered(minutes: int) -> None:
            self.told.append(f"recovered {minutes}")

        self.job = UserExportJob(
            load,
            self.exporter,
            self.state,
            3600,
            on_hold=on_hold,
            has_history=has_history,
            on_outage=on_outage,
            on_recovered=on_recovered,
            clock=self.clock,
        )

    @property
    def file(self) -> dict[str, Any]:
        return self.exporter.files[-1]


# The file


async def test_file_is_the_users_list_with_active_keys_only() -> None:
    rig = Rig(2)
    await rig.job.run()
    assert rig.file == {"users": [UUID(int=1).hex, UUID(int=2).hex]}


async def test_uploads_only_on_change_or_when_stale() -> None:
    rig = Rig(1)
    assert await rig.job.run()
    rig.clock.now += 60
    assert not await rig.job.run()

    rig.users.append(ExportedUser(id=UUID(int=2)))
    assert await rig.job.run()

    rig.clock.now += 3600
    assert await rig.job.run()
    assert len(rig.exporter.files) == 3


async def test_failed_upload_is_retried_on_next_run() -> None:
    rig = Rig(1)
    rig.exporter.fail = True
    assert not await rig.job.run()  # not raised: a failed minute is not a bot error
    rig.exporter.fail = False
    rig.clock.now += 60
    assert await rig.job.run()
    assert rig.file == {"users": [UUID(int=1).hex]}


async def failing_for(rig: Rig, minutes: int) -> None:
    for _ in range(minutes):
        rig.clock.now += 60
        await rig.job.run()


async def test_a_short_outage_says_nothing() -> None:
    rig = Rig(1)
    rig.exporter.fail = True
    await rig.job.run()
    await failing_for(rig, 3)
    rig.exporter.fail = False
    await failing_for(rig, 1)
    assert rig.told == []
    assert rig.state.outage is None


async def test_a_long_outage_is_told_once_then_every_six_hours_then_recovery() -> None:
    rig = Rig(1)
    rig.exporter.fail = True
    await rig.job.run()  # the first failure starts the outage
    await failing_for(rig, 60)
    assert rig.told == ["failing 5"]  # after 5 minutes, not every minute

    await failing_for(rig, 6 * 60)
    assert rig.told == ["failing 5", "failing 365"]

    rig.exporter.fail = False
    await failing_for(rig, 2)
    assert rig.told == ["failing 5", "failing 365", "recovered 421"]
    assert len(rig.exporter.files) == 1


class FakeRedis:
    def __init__(self, value: bytes) -> None:
        self.value = value

    async def get(self, key: str) -> bytes:
        return self.value


async def test_state_saved_by_the_previous_version_still_loads() -> None:
    # Before users.sls the saved state also held a generation; an upgraded bot ignores it.
    old = b'{"keys": ["aa"], "generation": 1764633600, "at": 1764633600.5}'
    last = await RedisExportState(FakeRedis(old)).get_last()  # type: ignore[arg-type]
    assert last == LastExport(frozenset({"aa"}), 1764633600.5)


# The guard before writing


async def test_small_seller_losing_two_of_three_is_uploaded() -> None:
    rig = Rig(3)
    await rig.job.run()
    del rig.users[:2]
    assert await rig.job.run()
    assert rig.held == []


async def test_expiry_alone_triggers_an_upload() -> None:
    # The list shrinks when a date passes, without any database change.
    rig = Rig(5)
    await rig.job.run()
    rig.users.pop()
    rig.clock.now += 60
    assert await rig.job.run()
    assert UUID(int=5).hex not in rig.file["users"]


async def test_large_drop_is_held_until_the_owner_confirms() -> None:
    rig = Rig(20)
    await rig.job.run()
    del rig.users[2:]  # 18 of 20 gone at once

    assert not await rig.job.run()
    assert not await rig.job.run()
    assert len(rig.exporter.files) == 1
    assert len(rig.held) == 1  # told once, not on every run
    held = rig.held[0]
    assert (held.removed, held.before, held.empty_database) == (18, 20, False)

    assert await rig.job.confirm(held.digest)
    assert await rig.job.run()
    assert len(rig.file["users"]) == 2


async def test_confirming_an_old_list_does_nothing() -> None:
    rig = Rig(20)
    await rig.job.run()
    del rig.users[2:]
    await rig.job.run()
    old = rig.held[0].digest
    del rig.users[1:]  # the list changed again, a new notice
    await rig.job.run()
    assert len(rig.held) == 2
    assert not await rig.job.confirm(old)


async def test_nine_removed_is_not_a_large_drop() -> None:
    rig = Rig(12)
    await rig.job.run()
    del rig.users[3:]  # 9 of 12: under the absolute minimum of 10
    assert await rig.job.run()


async def test_all_subscriptions_ended_uploads_an_empty_list() -> None:
    # A small seller whose last users all expired: the empty list revokes everyone.
    rig = Rig(3)
    await rig.job.run()
    rig.users.clear()
    rig.clock.now += 60
    assert await rig.job.run()
    assert rig.file["users"] == []
    assert rig.held == []

    # The next payment brings a key back.
    rig.users.append(ExportedUser(id=UUID(int=7)))
    assert await rig.job.run()
    assert rig.file["users"] == [UUID(int=7).hex]


async def test_many_ending_at_once_still_asks_the_owner() -> None:
    rig = Rig(12)
    await rig.job.run()
    rig.users.clear()
    assert not await rig.job.run()
    assert (rig.held[0].removed, rig.held[0].before, rig.held[0].empty_database) == (12, 12, False)
    assert await rig.job.confirm(rig.held[0].digest)
    assert await rig.job.run()
    assert rig.file["users"] == []


async def test_reinstalled_bot_with_empty_database_uploads_nothing() -> None:
    # No subscriptions at all: an empty database, not users who ended. The list stays empty,
    # is not uploaded, and the owner is told if this bot had uploaded keys before.
    state = MemoryState()
    old = Rig(3, state=state)
    await old.job.run()
    reinstalled = Rig(0, state=state, history=False)
    assert not await reinstalled.job.run()
    assert reinstalled.exporter.files == []
    assert reinstalled.held[0].empty_database
    # There is nothing to confirm: the button is not offered and a digest is not accepted.
    assert not await reinstalled.job.confirm("0" * 16) and not await reinstalled.job.run()
    assert reinstalled.exporter.files == []


async def test_reinstalled_bot_with_many_keys_before_is_held_without_a_button() -> None:
    # The same with a large list: still the empty-database notice, not a large drop to confirm.
    state = MemoryState()
    await Rig(20, state=state).job.run()
    reinstalled = Rig(0, state=state, history=False)
    assert not await reinstalled.job.run()
    held = reinstalled.held[0]
    assert (held.removed, held.before, held.empty_database) == (20, 20, True)
    state.confirmed = held.digest  # even a stray confirmation does not let it through
    assert not await reinstalled.job.run()
    assert reinstalled.exporter.files == []


async def test_fresh_install_without_users_uploads_nothing_and_says_nothing() -> None:
    rig = Rig(0, history=False)
    assert not await rig.job.run()
    assert rig.exporter.files == [] and rig.held == []
