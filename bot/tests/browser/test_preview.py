import asyncio
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from src.npd import ledger
from src.npd.browser_preview import PreviewCabinet
from src.npd.delivery import flush
from src.npd.issuer import issue_one


@pytest.fixture
def sale(tmp_path, monkeypatch):
    monkeypatch.setenv("NPD_ALLOW_SUBMISSION", "no")
    ledger.initialize(tmp_path, "123")
    key = str(uuid4())
    with closing(ledger.connect(tmp_path)) as db:
        ledger.record(db, key, "pending", "199.00", 30, datetime.now(timezone.utc).isoformat())
    return tmp_path, key


@pytest.mark.parametrize(
    "changes",
    [
        {"amount": "198.00"},
        {"payment": str(uuid4())},
        {"href": "https://example.invalid/print"},
        {"href": "https://lknpd.nalog.ru/api/v1/receipt/000000000001/demo123456/print"},
        {"href": ledger.receipt_url("000000000000", "demo123456") + "?x"},
        {"href": ledger.receipt_url("000000000000", "other123456")},
    ],
)
async def test_mismatch_never_reaches_buyer(sale, changes):
    root, key = sale
    exchange = AsyncMock(
        return_value={
            "amount": "199.00",
            "payment": key,
            "href": ledger.receipt_url("000000000000", "demo123456"),
            **changes,
        }
    )
    cabinet = PreviewCabinet(exchange)
    with closing(ledger.connect(root)) as db:
        await issue_one(db, cabinet)
    with closing(ledger.connect(root)) as db:
        assert not await issue_one(db, cabinet)
        assert tuple(db.execute("SELECT state,receipt FROM jobs").fetchone()) == ("unknown", None)
        bot = AsyncMock()
        await flush(db, AsyncMock(), AsyncMock(), bot, 999)
        bot.edit_message_reply_markup.assert_not_awaited()
        bot.send_message.assert_awaited_once()
        assert bot.send_message.call_args.kwargs["chat_id"] == 999
    exchange.assert_awaited_once()


async def test_claim_survives_interrupted_browser(sale):
    root, key = sale
    entered = asyncio.Event()

    async def hang(data):
        entered.set()
        await asyncio.Event().wait()

    exchange = AsyncMock(side_effect=hang)
    cabinet = PreviewCabinet(exchange)
    with closing(ledger.connect(root)) as db, closing(ledger.connect(root)) as other:
        first = asyncio.create_task(issue_one(db, cabinet))
        await asyncio.wait_for(entered.wait(), 2)
        assert not await issue_one(other, cabinet)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
    with closing(ledger.connect(root)) as db:
        ledger.record(db, key, "pending", "199.00")
        assert not await issue_one(db, cabinet)
        with db:
            db.execute("UPDATE jobs SET changed=0")
        bot = AsyncMock()
        for _ in range(2):
            await flush(db, AsyncMock(), AsyncMock(), bot, 999)
        assert db.execute("SELECT state FROM jobs").fetchone()[0] == "unknown"
        assert not await issue_one(db, cabinet)
        bot.send_message.assert_awaited_once()
    exchange.assert_awaited_once()


@pytest.mark.parametrize("flag", [None, "yes"])
async def test_preview_requires_explicit_offline_mode(sale, monkeypatch, flag):
    root, _ = sale
    if flag is None:
        monkeypatch.delenv("NPD_ALLOW_SUBMISSION")
    else:
        monkeypatch.setenv("NPD_ALLOW_SUBMISSION", flag)
    exchange = AsyncMock()
    with closing(ledger.connect(root)) as db:
        await issue_one(db, PreviewCabinet(exchange))
        assert db.execute("SELECT state FROM jobs").fetchone()[0] == "auth"
    exchange.assert_not_awaited()
