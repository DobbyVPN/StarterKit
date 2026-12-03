import json
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional
from uuid import UUID

import pytest

from src.infrastructure.dobby.export_job import Held, LastExport, UserExportJob
from src.infrastructure.dobby.exporter import ExportedUser


class MemoryState:
    def __init__(self) -> None:
        self.last: Optional[LastExport] = None
        self.held: Optional[str] = None
        self.confirmed: Optional[str] = None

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
        self.files.append(json.loads(content))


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

        async def load() -> list[ExportedUser]:
            return list(self.users)

        async def on_hold(held: Held) -> None:
            self.held.append(held)

        async def has_history() -> bool:
            return history

        self.job = UserExportJob(
            load,
            self.exporter,
            self.state,
            3600,
            on_hold=on_hold,
            has_history=has_history,
            clock=self.clock,
        )

    @property
    def file(self) -> dict[str, Any]:
        return self.exporter.files[-1]


# The file


async def test_file_is_the_agreed_json_with_active_keys_only() -> None:
    rig = Rig(2)
    await rig.job.run()
    assert rig.file == {
        "schema": 1,
        "generation": 1_000_000,
        "users": [UUID(int=1).hex, UUID(int=2).hex],
    }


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
    with pytest.raises(ConnectionError):
        await rig.job.run()
    rig.exporter.fail = False
    rig.clock.now += 60
    assert await rig.job.run()


# generation


async def test_unchanged_rewrite_keeps_the_generation() -> None:
    rig = Rig(1)
    await rig.job.run()
    first = rig.file["generation"]
    rig.clock.now += 3600
    await rig.job.run()
    assert await rig.job.run(force=True)
    assert [f["generation"] for f in rig.exporter.files] == [first, first, first]


async def test_a_change_gets_a_newer_generation_even_within_the_same_second() -> None:
    rig = Rig(2)
    await rig.job.run()
    rig.users.pop()
    await rig.job.run()
    rig.clock.now += 120
    rig.users.append(ExportedUser(id=UUID(int=9)))
    await rig.job.run()
    generations = [f["generation"] for f in rig.exporter.files]
    assert generations == [1_000_000, 1_000_001, 1_000_120]


async def test_reinstalled_bot_does_not_go_backwards() -> None:
    # Old bot uploaded generation G; the new one has no state but a later clock.
    old = Rig(3)
    await old.job.run()
    new = Rig(3)
    new.clock.now = old.clock.now + 86400
    await new.job.run()
    assert new.file["generation"] > old.file["generation"]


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
