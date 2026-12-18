"""Only synthetic transactions, isolated SQLite and mock Telegram objects."""

import asyncio
import json
import os
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from aiogram.types import Chat
from aiogram_dialog.api.entities.events import EVENT_CONTEXT_KEY

from src.core.constants import CONFIG_KEY, CONTAINER_KEY, USER_KEY
from src.core.enums import Currency, PaymentGatewayType, Role, TransactionStatus
from src.npd import cards, ledger
from src.npd.browser_worker import browser_step
from src.npd.delivery import collect, flush
from src.telegram.states import Receipts
from tests.dobby.test_receipt_ui import bind


async def scenario(mode, amount, root):
    ledger.ROOT = root
    ledger.initialize(root, "123")
    pid = uuid4()
    key = str(pid)
    user = Obj(id=12, telegram_id=1001, role=Role.USER)
    chat = Chat(id=user.telegram_id, type="private")
    tx = Obj(
        payment_id=pid,
        user_id=user.id,
        is_test=False,
        gateway_type=PaymentGatewayType.YOOKASSA,
        currency=Currency.RUB,
        status=TransactionStatus.COMPLETED,
        plan_snapshot=Obj(duration=30),
        pricing=Obj(final_amount=Decimal(amount)),
    )
    fetch = AsyncMock(
        return_value={
            "id": key,
            "recipient": {"account_id": "123"},
            "status": "succeeded",
            "paid": True,
            "test": False,
            "amount": {"value": amount, "currency": "RUB"},
            "captured_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    bot = AsyncMock()
    manager = Obj(
        is_preview=lambda: False,
        dialog_data={},
        middleware_data={
            EVENT_CONTEXT_KEY: Obj(chat=chat),
            USER_KEY: user,
            CONFIG_KEY: Obj(bot=Obj(owner_id=999)),
            CONTAINER_KEY: Mock(get=AsyncMock(return_value=Mock(get=lambda key, **kw: key))),
        },
        current_context=lambda: Obj(state=Receipts.ADMIN),
    )
    transactions = Obj(get_by_payment_id=AsyncMock(return_value=tx))
    users = Obj(get_by_id=AsyncMock(return_value=user))
    results = []

    async def exchange(data):
        print("SALE " + json.dumps(data), flush=True)  # noqa: T201
        result = json.loads(await asyncio.wait_for(asyncio.to_thread(input), 15))
        results.append(result)
        if mode == "lost":
            raise TimeoutError
        return result

    gateway = Obj(data=Obj(settings=Obj(shop_id="123")), receipt_payment=fetch)

    async def step(connection):
        return await browser_step(
            connection, transactions, gateway, exchange, session_active=mode != "expired"
        )

    with closing(ledger.connect()) as db, closing(ledger.connect()) as other:
        await asyncio.gather(collect(db, tx, fetch), collect(other, tx, fetch))
        await bind(Obj(key=key, chat=chat, manager=manager, bot=bot))
        await asyncio.gather(step(db), step(other))
        if mode == "retry":
            bot.edit_message_reply_markup.side_effect = [TimeoutError(), None]
            await flush(db, transactions, users, bot, 999)
            assert db.execute("SELECT state FROM jobs").fetchone()[0] == "ready"
            with db:
                db.execute("UPDATE jobs SET due=0")
    with closing(ledger.connect()) as db:
        await collect(db, tx, fetch)
        assert not await step(db)
        for _ in range(2):
            await flush(db, transactions, users, bot, 999)
        rows = db.execute("SELECT * FROM jobs").fetchall()
        assert len(rows) == 1
        state = rows[0]["state"]
        if mode in ("expired", "lost"):
            assert state == {"expired": "auth", "lost": "unknown"}[mode]
            bot.send_message.assert_awaited_once()
            assert bot.send_message.call_args.kwargs["chat_id"] == 999
            bot.edit_message_reply_markup.assert_not_awaited()
        else:
            assert state == "sent"
            bot.send_message.assert_not_awaited()
            assert bot.edit_message_reply_markup.await_count == (2 if mode == "retry" else 1)
            edit = bot.edit_message_reply_markup.call_args.kwargs
            assert (edit["chat_id"], edit["message_id"]) == (1001, 77)
            keyboard = edit["reply_markup"].inline_keyboard
            assert keyboard[0][0].copy_text.text == "https://example.invalid/secret"
            button = keyboard[-2][0]
            assert button.url == results[0]["href"] == cards.previous(db, key, 1001)
            assert button.text == "Посмотреть чек · " + cards.currency(amount)
            assert cards.previous(db, key, 1002) is None
        assert len(results) == int(mode != "expired")
        print("OK", mode, amount, state, "forms", len(results), flush=True)  # noqa: T201


async def main():
    if not __debug__ or os.getenv("NPD_ALLOW_SUBMISSION") != "no":
        raise RuntimeError
    os.environ["STARTERKIT_RECEIPTS"] = ledger.MODE
    for mode, amount in [
        ("normal", "199.00"),
        ("retry", "555.00"),
        ("lost", "999.00"),
        ("normal", "1799.00"),
        ("expired", "199.00"),
    ]:
        with tempfile.TemporaryDirectory() as tmp:
            await scenario(mode, amount, Path(tmp))


if __name__ == "__main__":
    asyncio.run(main())
