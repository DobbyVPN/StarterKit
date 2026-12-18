import asyncio
import json
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from src.application.dto.payment_gateway import YooKassaGatewaySettingsDto
from src.application.use_cases.gateways.commands.payment import _schedule_receipt
from src.core.enums import Currency, PaymentGatewayType, TransactionStatus
from src.infrastructure.payment_gateways.yookassa import YookassaGateway
from src.infrastructure.taskiq.tasks import npd
from src.infrastructure.taskiq.tasks.npd import process
from src.npd import session as auth
from src.npd.delivery import collect, flush
from src.npd.issuer import Cabinet, issue_one, run
from src.npd.ledger import MODE, connect, enabled, initialize, refund, verify


@pytest.fixture
def case(tmp_path):
    initialize(tmp_path, "123")
    db = connect(tmp_path)
    pid = uuid4()
    tx = Obj(
        payment_id=pid,
        user_id=7,
        gateway_type=PaymentGatewayType.YOOKASSA,
        is_test=False,
        currency=Currency.RUB,
        status=TransactionStatus.COMPLETED,
        plan_snapshot=Obj(duration=90),
        pricing=Obj(final_amount=Decimal("555.00")),
    )
    pay = {
        "id": str(pid),
        "recipient": {"account_id": "123"},
        "status": "succeeded",
        "paid": True,
        "test": False,
        "amount": {"currency": "RUB", "value": "555.00"},
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    buyer = Obj(id=7, telegram_id=10001)
    out = Obj(
        db=db,
        tx=tx,
        key=str(pid),
        pay=pay,
        bot=AsyncMock(),
        buyer=buyer,
        users=Obj(get_by_id=AsyncMock(return_value=buyer)),
        transactions=Obj(get_by_payment_id=AsyncMock(return_value=tx)),
        row=lambda: db.execute("SELECT * FROM jobs").fetchone(),
    )
    yield out
    db.close()


async def send(c):
    await flush(c.db, c.transactions, c.users, c.bot, 999)


async def test_off_by_default_and_gateway_payload(monkeypatch):
    gateway = Obj(
        data=Obj(currency="RUB", settings=Obj(customer="test@example.invalid", vat_code=1)),
        PAYMENT_MODE="full_payment",
        PAYMENT_SUBJECT="service",
        _get_bot_redirect_url=AsyncMock(return_value="https://example.invalid"),
    )
    for mode in ("", "1", "company", MODE):
        monkeypatch.setenv("STARTERKIT_RECEIPTS", mode)
        assert enabled() == (mode == MODE)
        data = await YookassaGateway._create_payment_payload(gateway, "199", "VPN")
        assert ("receipt" in data) == (mode != MODE)


@pytest.mark.parametrize(
    "changes",
    [
        {"is_test": True},
        {"currency": Currency.USD},
        {"status": TransactionStatus.PENDING},
        {"status": TransactionStatus.CANCELED},
        {"gateway_type": PaymentGatewayType.TELEGRAM_STARS},
        {"pricing": Obj(final_amount=Decimal("0"))},
    ],
)
async def test_excluded(case, changes):
    case.tx.__dict__.update(changes)
    api = AsyncMock()
    await collect(case.db, case.tx, api)
    assert case.row() is None
    api.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {"test": True},
        {"test": None},
        {"paid": False},
        {"status": "canceled"},
        {"id": "other"},
        {"recipient": {"account_id": "456"}},
        {"amount": {"value": "555", "currency": "USD"}},
        {"amount": {"value": "555.01", "currency": "RUB"}},
        {"captured_at": "2020-01-01T00:00:00Z"},
        {"captured_at": "invalid"},
        {"refunded_amount": {"value": "1.00"}},
    ],
)
async def test_fail_closed(case, changes):
    verify(case.db, case.tx, case.pay | changes)
    assert case.row()["state"] in ("invalid", "sandbox", "refund")
    assert not await issue_one(case.db, AsyncMock())


async def test_complete_local_round_trip(case, tmp_path, npd_key):
    c = case
    response = Obj(all=lambda: [(c.tx.payment_id, c.tx.status)])
    gateway = Obj(
        data=Obj(settings=Obj(shop_id="123")), receipt_payment=AsyncMock(return_value=c.pay)
    )
    args = (
        c.db,
        Obj(execute=AsyncMock(return_value=response)),
        c.transactions,
        c.users,
        Obj(system=AsyncMock(return_value=gateway)),
        c.bot,
        999,
        "",
    )
    await process(*args)
    assert c.row()["state"] == "pending"
    session = tmp_path / "private.json"
    auth.save(
        session, {"shop": "123", "inn": "000000000000", "refreshToken": "mock", "deviceId": "lab"}
    )
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/api/v1/auth/token":
            return httpx.Response(
                200, json={"inn": "000000000000", "token": "offline", "refreshToken": "next"}
            )
        assert req.headers["authorization"] == "Bearer offline"
        body = json.loads(req.content)
        assert body["totalAmount"] == "555.00"
        assert body["services"][0]["name"] == "Услуга по оптимизации сетевого подключения"
        assert body["services"][0]["amount"] == "555.00"
        assert datetime.fromisoformat(body["operationTime"]) == datetime.fromisoformat(
            c.pay["captured_at"]
        )
        assert body["client"] == {"incomeType": "FROM_INDIVIDUAL"}
        return httpx.Response(200, json={"approvedReceiptUuid": "mock123456"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://test.invalid"
    ) as client:
        cabinet = Cabinet(client, session)
        await asyncio.gather(issue_one(c.db, cabinet), issue_one(c.db, cabinet))
        assert not await issue_one(c.db, cabinet)
    assert calls.count("/api/v1/income") == 1
    assert session.stat().st_mode & 0o777 == 0o600
    await process(*args)
    await process(*args)
    assert c.row()["state"] == "sent" and c.row()["receipt"] is None
    c.bot.send_message.assert_awaited_once()
    msg = c.bot.send_message.call_args.kwargs
    assert msg["chat_id"] == 10001
    assert msg["reply_markup"].inline_keyboard[0][0].url.endswith("/mock123456/print")
    gateway.receipt_payment.assert_awaited_once()


async def test_unknown_not_retried_after_restart(case, tmp_path):
    c = case
    cabinet = AsyncMock()
    cabinet.issue.side_effect = TimeoutError("secret")
    verify(c.db, c.tx, c.pay)
    await issue_one(c.db, cabinet)
    other = connect(tmp_path)
    try:
        verify(other, c.tx, c.pay)
        assert not await issue_one(other, cabinet)
    finally:
        other.close()
    await send(c)
    await send(c)
    assert c.row()["state"] == "unknown"
    cabinet.issue.assert_awaited_once()
    c.bot.send_message.assert_awaited_once()
    assert c.bot.send_message.call_args.kwargs["chat_id"] == 999
    assert "secret" not in str(c.bot.send_message.call_args)


async def test_delivery_retry_no_second_receipt(case):
    c = case
    verify(c.db, c.tx, c.pay)
    cabinet = AsyncMock()
    cabinet.issue.return_value = (
        "https://lknpd.nalog.ru/api/v1/receipt/000000000000/mock123456/print"
    )
    await issue_one(c.db, cabinet)
    c.bot.send_message.side_effect = [TimeoutError(), None]
    await send(c)
    with c.db:
        c.db.execute("UPDATE jobs SET due=0")
    await send(c)
    cabinet.issue.assert_awaited_once()
    assert c.row()["state"] == "sent"


async def test_refund_and_crash(case):
    c = case
    verify(c.db, c.tx, c.pay)
    with c.db:
        c.db.execute("UPDATE jobs SET state='issuing',changed=0")
    await send(c)
    assert c.row()["state"] == "unknown"
    refund(c.db, c.key)
    await send(c)
    refund(c.db, c.key)
    await send(c)
    assert c.row()["state"] == "refund"
    assert c.bot.send_message.await_count == 2
    assert not await issue_one(c.db, AsyncMock())


async def test_wrong_recipient_or_link(case):
    c = case
    verify(c.db, c.tx, c.pay)
    cabinet = AsyncMock()
    cabinet.issue.return_value = "https://example.invalid/print"
    await issue_one(c.db, cabinet)
    await send(c)
    c.bot.send_message.assert_not_awaited()
    c.buyer.id = 8
    with c.db:
        c.db.execute(
            "UPDATE jobs SET due=0,receipt='https://lknpd.nalog.ru/api/v1/receipt/000000000000/mock123456/print'"
        )
    await send(c)
    c.bot.send_message.assert_not_awaited()


def test_settings_are_optional_only_in_npd(monkeypatch):
    obj = YooKassaGatewaySettingsDto(
        shop_id="123", api_key=SecretStr("offline"), display_name="shop"
    )
    monkeypatch.delenv("STARTERKIT_RECEIPTS", raising=False)
    assert not obj.is_configured
    assert "customer" in [s["field"] for s in obj.as_list]
    monkeypatch.setenv("STARTERKIT_RECEIPTS", MODE)
    assert obj.is_configured
    assert "customer" not in [s["field"] for s in obj.as_list]


async def test_auth_failure_and_stale(case):
    c = case
    verify(c.db, c.tx, c.pay)
    cabinet = AsyncMock()
    cabinet.authorize.side_effect = ValueError()
    await issue_one(c.db, cabinet)
    assert c.row()["state"] == "auth"
    with c.db:
        c.db.execute("UPDATE jobs SET changed=0,state='pending'")
    await issue_one(c.db, cabinet)
    assert c.row()["state"] == "stale"
    cabinet.issue.assert_not_awaited()


async def test_no_submission_by_default(monkeypatch):
    monkeypatch.setenv("STARTERKIT_RECEIPTS", MODE)
    monkeypatch.delenv("NPD_ALLOW_SUBMISSION", raising=False)
    with pytest.raises(SystemExit):
        await run()


async def test_payment_hook_and_queue_failure(case, monkeypatch):
    schedule = AsyncMock(side_effect=RuntimeError("offline"))
    monkeypatch.setattr(npd, "sync_receipts", Obj(kiq=schedule), raising=False)
    monkeypatch.delenv("STARTERKIT_RECEIPTS", raising=False)
    await _schedule_receipt(case.tx)
    schedule.assert_not_awaited()
    monkeypatch.setenv("STARTERKIT_RECEIPTS", MODE)
    await _schedule_receipt(case.tx)
    schedule.assert_awaited_once_with(payment=case.key)


async def test_session_must_match_shop(case, tmp_path, npd_key):
    c = case
    path = tmp_path / "session.json"
    auth.save(path, {"shop": "456"})
    verify(c.db, c.tx, c.pay)
    client = AsyncMock()
    await issue_one(c.db, Cabinet(client, path))
    client.post.assert_not_awaited()
    assert c.row()["state"] == "auth"
