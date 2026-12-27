"""Run in a fresh interpreter so all decorators bind to the local broker."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

from src.__main__ import application
from src.core.config import AppConfig
from src.infrastructure.database.local_state import initialize, state_path
from src.infrastructure.database.sqlite_schema import create_sales_file
from src.infrastructure.dobby.export_job import UserExportJob
from src.infrastructure.taskiq.broker import broker
from src.infrastructure.taskiq.local import LocalBroker, background, discover
from src.infrastructure.taskiq.scheduler import PeriodicSource


async def run(path: Path) -> None:
    create_sales_file(path)
    initialize(state_path(path))
    app = application()
    assert isinstance(broker, LocalBroker)
    discover()
    jobs = PeriodicSource().jobs
    assert all(broker.find_task(job.task_name) for job in jobs)
    assert not any(
        job.task_name.endswith(
            (
                ":sync_receipts",
                ":sweep_pending_payments_task",
                ":cancel_old_transactions_task",
                ":renewal_reminders_task",
            )
        )
        for job in jobs
    )
    assert any(job.task_name.endswith(":monitor_task") for job in jobs)
    # Exercise only the heartbeat. Never invoke a gateway, Telegram or an export.
    scheduled = [job for job in jobs if job.task_name.endswith(":export_users_task")]
    assert len(scheduled) == 1
    container = app.state.dishka_container
    with (
        broker.ownership(),
        patch("src.infrastructure.taskiq.scheduler.PeriodicSource") as source,
        patch.object(UserExportJob, "run", AsyncMock(return_value=False)) as export,
        patch("src.infrastructure.taskiq.local.os.kill") as terminate,
    ):
        source.return_value.jobs = scheduled
        async with background(broker, AppConfig.get(), container):
            async with asyncio.timeout(10):
                while not await broker.store.get("starterkit:worker:tick"):
                    await asyncio.sleep(0.03)
        terminate.assert_not_called()
        export.assert_awaited_once()
        with broker.store.connect() as db:
            assert not db.execute("SELECT id FROM jobs").fetchall()
    await container.close()


if __name__ == "__main__":
    sales = AppConfig.get().database.sqlite_path
    assert sales is not None
    asyncio.run(run(sales))
