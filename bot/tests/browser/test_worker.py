import asyncio
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from src.core.enums import Currency, PaymentGatewayType, TransactionStatus
from src.npd import ledger
from src.npd.browser_worker import browser_step
from src.npd.delivery import collect


@pytest.fixture
async def order(tmp_path, monkeypatch):
    monkeypatch.setenv("STARTERKIT_RECEIPTS", ledger.MODE)
    monkeypatch.setenv("NPD_ALLOW_SUBMISSION", "no")
    ledger.initialize(tmp_path, "123")
    tx = Obj(
        payment_id=uuid4(),
        gateway_type=PaymentGatewayType.YOOKASSA,
        status=TransactionStatus.COMPLETED,
        is_test=False,
        currency=Currency.RUB,
        pricing=Obj(final_amount=Decimal("199")),
        plan_snapshot=Obj(duration=30),
    )
    data = {
        "id": str(tx.payment_id),
        "recipient": {"account_id": "123"},
        "test": False,
        "status": "succeeded",
        "paid": True,
        "amount": {"currency": "RUB", "value": "199.00"},
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    fetch = AsyncMock(return_value=data)
    gateway = Obj(data=Obj(settings=Obj(shop_id="123")), receipt_payment=fetch)
    transactions = Obj(get_by_payment_id=AsyncMock(return_value=tx))

    async def simulate(request):
        return {**request, "href": ledger.receipt_url("000000000000", "demo123456")}

    browser = AsyncMock(side_effect=simulate)

    async def step():
        with closing(ledger.connect(tmp_path)) as other:
            return await browser_step(other, transactions, gateway, browser)

    with closing(ledger.connect(tmp_path)) as db:
        await collect(db, tx, fetch)
        yield Obj(db=db, tx=tx, data=data, fetch=fetch, gateway=gateway, step=step, browser=browser)


@pytest.mark.parametrize(
    "patch,expected",
    [
        ({"status": "waiting_for_capture"}, "invalid"),
        ({"paid": False}, "invalid"),
        ({"test": True}, "invalid"),
        ({"recipient": {"account_id": "321"}}, "invalid"),
        ({"amount": {"value": "198.00", "currency": "RUB"}}, "invalid"),
        ({"id": str(uuid4())}, "invalid"),
        ({"refunded_amount": {"value": "1.00", "currency": "RUB"}}, "refund"),
    ],
)
async def test_last_check_blocks_browser(order, patch, expected):
    order.data.update(patch)
    await order.step()
    assert order.db.execute("SELECT state FROM jobs").fetchone()[0] == expected
    assert not await order.step()
    order.browser.assert_not_awaited()


async def test_gateway_timeout_before_browser(order):
    order.fetch.side_effect = TimeoutError
    await order.step()
    assert order.db.execute("SELECT state FROM jobs").fetchone()[0] == "check"
    order.browser.assert_not_awaited()


@pytest.mark.parametrize(
    "setting,value", [("STARTERKIT_RECEIPTS", ""), ("NPD_ALLOW_SUBMISSION", "yes")]
)
async def test_disabled(order, monkeypatch, setting, value):
    monkeypatch.setenv(setting, value)
    assert not await order.step()
    order.browser.assert_not_awaited()


async def test_parallel_recheck_has_one_winner(order):
    gate = asyncio.Barrier(2)

    async def simultaneous(pid):
        assert pid == order.tx.payment_id
        await asyncio.wait_for(gate.wait(), timeout=2)
        return order.data

    order.fetch.side_effect = simultaneous
    await asyncio.gather(order.step(), order.step())
    await collect(order.db, order.tx, order.fetch)
    assert not await order.step()
    order.browser.assert_awaited_once()
    assert order.db.execute("SELECT state FROM jobs").fetchone()[0] == "ready"


async def test_old_link_never_goes_to_another_order(order):
    await order.step()
    first = str(order.tx.payment_id)
    assert ledger.change(order.db, first, "ready", "sent", receipt=None)
    order.tx.payment_id = uuid4()
    order.data["id"] = str(order.tx.payment_id)
    await collect(order.db, order.tx, order.fetch)
    await order.step()
    row = order.db.execute("SELECT state,receipt FROM jobs WHERE payment != ?", (first,)).fetchone()
    assert tuple(row) == ("unknown", None)
    assert not await order.step()
    assert order.browser.await_count == 2
    assert order.db.execute("SELECT payment FROM receipt_bindings").fetchone()[0] == first


async def test_stop_during_confirmation_and_restart(order):
    async def stop(_):
        ledger.set_pause(order.db, True)
        return order.data

    order.fetch.side_effect = stop
    await order.step()
    assert not await order.step()
    order.browser.assert_not_awaited()
    assert order.db.execute("SELECT state FROM jobs").fetchone()[0] == "held"
    assert ledger.set_pause(order.db, False, 1)
    assert not await order.step()
    order.browser.assert_not_awaited()


async def test_delayed_payment_after_resume_held(order):
    ledger.set_pause(order.db, True)
    first, second = str(uuid4()), str(uuid4())
    ledger.record(order.db, first, "pending", "199", 30, order.data["captured_at"])
    ledger.set_pause(order.db, False, 1)
    ledger.record(order.db, second, "pending", "199", 30, order.data["captured_at"])
    assert order.db.execute("SELECT COUNT(*) FROM jobs WHERE state='held'").fetchone()[0] == 3
    assert not await order.step()
    order.browser.assert_not_awaited()
    ledger.record(
        order.db, str(uuid4()), "pending", "199", 30, datetime.now(timezone.utc).isoformat()
    )
    assert order.db.execute("SELECT COUNT(*) FROM jobs WHERE state='pending'").fetchone()[0] == 1
