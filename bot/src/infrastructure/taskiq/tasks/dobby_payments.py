import asyncio
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject
from redis.asyncio import Redis

from src.core.seller import manual
from src.infrastructure.dobby.payment_check import PaymentStatusChecker
from src.infrastructure.dobby.signals import signal
from src.infrastructure.taskiq.broker import broker
from src.infrastructure.taskiq.schedules import PERIODIC


# Fast checks of one new payment: every few seconds at first, then less often (see
# FAST_POLL_SCHEDULE). Each run checks once and schedules the next run, so no database
# session is held while waiting.
@broker.task(retry_on_error=False)
@inject(patch_module=True)
async def watch_payment_task(
    payment_id: UUID, delay: int, checker: FromDishka[PaymentStatusChecker]
) -> None:
    if manual():
        return
    await asyncio.sleep(delay)
    next_delay = await checker.fast_check(payment_id)
    if next_delay is not None:
        await watch_payment_task.kiq(payment_id, next_delay)  # type: ignore[call-overload]


# Every minute: all pending payments, including ones whose fast checks were lost on a
# restart. Gives up on payments older than GIVE_UP_AFTER.
@broker.task(**PERIODIC["dobby_payments:sweep_pending_payments_task"])
@inject(patch_module=True)
async def sweep_pending_payments_task(
    checker: FromDishka[PaymentStatusChecker], redis: FromDishka[Redis]
) -> None:
    if manual():
        return
    failures = await checker.sweep()
    await signal(redis, "payments")
    await signal(redis, "gateway_error" if failures else "gateway_ok")
