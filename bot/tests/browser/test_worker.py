import asyncio
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from src.core.enums import Currency, PaymentGatewayType, TransactionStatus
from src.npd import cards, ledger, recovery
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


@pytest.fixture
def interrupted(order, tmp_path, monkeypatch):
    monkeypatch.setenv("NPD_SHOP", "123")
    monkeypatch.setenv("NPD_BROWSER_RELEASE", "confirmed")
    monkeypatch.setattr(cards, "cipher", lambda: cipher)
    cipher = Fernet(Fernet.generate_key())
    ref = str(order.tx.payment_id)
    db = order.db
    assert ledger.claim_issue(db, ref, 0)
    with db:
        db.execute(
            "create table browser_attempts(payment text primary key,started real,cents integer)"
        )
        db.execute("insert into browser_attempts values (?,0,19900)", (ref,))
        recovery.arm(db, ref)

    async def restart():
        with closing(ledger.connect(tmp_path)) as other:
            await recovery.follow_up(
                other,
                Obj(get_by_payment_id=AsyncMock(return_value=order.tx)),
                order.gateway,
                "browser",
            )

    def due():
        with db:
            db.execute("update jobs set due=0")

    def state():
        return db.execute("select state,receipt from jobs").fetchone()

    return Obj(
        ref=ref,
        run=restart,
        state=state,
        due=due,
        link=ledger.receipt_url("123456789012", "sample123"),
    )


async def test_restart_after_lost_reply_and_delayed_document(order, interrupted, monkeypatch):
    item = interrupted
    lookup = AsyncMock(side_effect=[None, item.link])
    monkeypatch.setattr(recovery, "lookup", lookup)
    check = Mock(side_effect=[False, TimeoutError, True])
    monkeypatch.setattr(recovery, "printable", check)
    await item.run()
    lookup.assert_not_awaited()
    item.due()
    await asyncio.gather(item.run(), item.run())
    lookup.assert_awaited_once()
    assert item.state()[0] == "lookup"
    item.due()
    await item.run()
    assert item.state()[0] == "document"
    assert (
        item.link.encode()
        not in order.db.execute("select payload from receipt_followup").fetchone()[0]
    )
    for _ in range(2):
        item.due()
        await item.run()
        assert tuple(item.state()) == ("document", None)
        await item.run()
    item.due()
    await item.run()
    assert tuple(item.state()) == ("ready", item.link)
    assert lookup.await_count == 2 and check.call_count == 3
    assert not await order.step()
    assert order.db.execute("select count(*) from browser_attempts").fetchone()[0] == 1
    order.browser.assert_not_awaited()


async def test_ambiguous_match_never_reissues(order, interrupted, monkeypatch):
    item = interrupted
    item.due()
    fetch = AsyncMock(side_effect=ValueError)
    monkeypatch.setattr(recovery, "lookup", fetch)
    await item.run()
    await item.run()
    assert item.state()[0] == "unknown"
    fetch.assert_awaited_once()
    assert not await order.step()


async def test_pause_and_refund_before_delivery(order, interrupted, monkeypatch):
    item = interrupted
    recovery.remember(order.db, item.ref, item.link)
    ledger.set_pause(order.db, True)
    check = Mock(return_value=True)
    monkeypatch.setattr(recovery, "printable", check)
    await item.run()
    assert item.state()[0] == "document"
    ledger.set_pause(order.db, False, 1)
    order.data["refunded_amount"] = {"value": "199"}
    await item.run()
    assert item.state()[0] == "refund"
    check.assert_not_called()


async def test_no_recovery_for_past_unknown(order, monkeypatch):
    ledger.change(order.db, str(order.tx.payment_id), "pending", "unknown")
    monkeypatch.setenv("NPD_SHOP", "123")
    fetch = AsyncMock()
    monkeypatch.setattr(recovery, "lookup", fetch)
    await recovery.follow_up(order.db, None, None, "simulation")
    fetch.assert_not_awaited()


def test_document_endpoint_uses_fixed_origin_without_redirects(monkeypatch):
    client = Mock()
    monkeypatch.setattr(recovery.http.client, "HTTPSConnection", client)
    conn = client.return_value
    response = conn.getresponse.return_value
    link = ledger.receipt_url("123456789012", "sample123")
    with pytest.raises(ValueError):
        recovery.printable("https://example.invalid/print")
    client.assert_not_called()
    response.status = 302
    assert not recovery.printable(link)
    response.status = 200
    response.headers.get_content_type.return_value = "text/html"
    response.read.return_value = b"<html>not ready</html>"
    assert not recovery.printable(link)
    response.read.return_value = b"%PDF-1.7"
    assert recovery.printable(link)
    client.assert_called_with("lknpd.nalog.ru", timeout=6)
    conn.request.assert_called_with("GET", "/api/v1/receipt/123456789012/sample123/print")
    assert conn.close.call_count == 3


async def test_lookup_connection_never_grants_submission(order, interrupted, monkeypatch):
    item = interrupted
    writer = Mock(drain=AsyncMock())
    reader = Mock(readline=AsyncMock(return_value=b'{"check":"unexpected"}'))
    monkeypatch.setattr(
        recovery.asyncio, "open_unix_connection", AsyncMock(return_value=(reader, writer))
    )
    job = order.db.execute("select * from jobs").fetchone()
    with pytest.raises(ValueError):
        await recovery.lookup(job, "123", "browser")
    writer.write.assert_called_once()
    assert b'"lookup": true' in writer.write.call_args.args[0]
    writer.write_eof.assert_called_once()
    writer.close.assert_called_once()
    assert item.state()[0] == "lookup"


async def test_wait_limit_flags_owner_without_resubmitting(order, interrupted, monkeypatch):
    item = interrupted
    monkeypatch.setattr(recovery, "DELAYS", (1,))
    monkeypatch.setattr(recovery, "lookup", AsyncMock(return_value=None))
    for _ in range(2):
        item.due()
        await item.run()
    assert item.state()[0] == "unknown"
    assert not await order.step()
