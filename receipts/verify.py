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
from src.npd.recovery import follow_up
from src.npd.delivery import collect, flush
from src.telegram.states import Receipts
from tests.dobby.test_receipt_ui import bind


async def scenario(mode, amount, root):
    ledger.ROOT = root
    ledger.initialize(root, "456")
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
            "recipient": {"account_id": "456"},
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
    gateway = Obj(data=Obj(settings=Obj(shop_id="456")),receipt_payment=fetch)
    with closing(ledger.connect()) as db:
        await collect(db,tx,fetch)
        await bind(Obj(key=key,chat=chat,manager=manager,bot=bot))
        if mode=="refund":
            bad=dict(fetch.return_value,refunded_amount={"value":"1.00","currency":"RUB"})
            fetch.side_effect=[fetch.return_value,bad]
        if mode=="pause":
            ledger.set_pause(db,True)
        await browser_step(db,transactions,gateway)
        assert not await browser_step(db,transactions,gateway)
        if mode=="normal":
            assert db.execute("SELECT state FROM jobs").fetchone()[0]=="document"
            with closing(ledger.connect()) as fresh:
                await follow_up(fresh,transactions,gateway,"simulation")
        for _ in range(2):
            await flush(db,transactions,users,bot,999)
        state=db.execute("SELECT state FROM jobs").fetchone()[0]
        print(mode,state,"payment checks",fetch.await_count)
        if mode=="normal":
            assert state=="sent" and fetch.await_count==4
            bot.edit_message_reply_markup.assert_awaited_once()
            edit=bot.edit_message_reply_markup.call_args.kwargs
            assert (edit["chat_id"],edit["message_id"])==(1001,77)
            button=edit["reply_markup"].inline_keyboard[-2][0]
            assert button.url==ledger.receipt_url("000000000000","demo"+pid.hex)==cards.previous(db,key,1001)
            assert not cards.previous(db,key,1002)
            bot.send_message.assert_not_awaited()
        else:
            assert state=={"pause":"held","refund":"refund","mismatch":"unknown"}[mode]
            bot.send_message.assert_awaited_once()
            assert bot.send_message.call_args.kwargs["chat_id"]==999
            bot.edit_message_reply_markup.assert_not_awaited()


async def burst(root, count=4):
    ledger.ROOT = root
    ledger.initialize(root, "456")
    paid = datetime.now(timezone.utc).isoformat()
    orders = {uuid4(): n+100 for n in range(count)}
    async def get_tx(pid):
        await asyncio.sleep(0)
        return Obj(payment_id=pid,user_id=orders[pid],is_test=False,
                   gateway_type=PaymentGatewayType.YOOKASSA,currency=Currency.RUB,
                   status=TransactionStatus.COMPLETED, plan_snapshot=Obj(duration=30),
                   pricing=Obj(final_amount=Decimal("199.00")))
    async def fetch(pid):
        await asyncio.sleep(0)
        return dict(id=str(pid),recipient=dict(account_id="456"),status="succeeded",
                    paid=True,test=False,amount=dict(value="199.00",currency="RUB"),captured_at=paid)
    tx=Obj(get_by_payment_id=get_tx)
    users=Obj(get_by_id=AsyncMock(side_effect=lambda uid: Obj(id=uid,telegram_id=uid+1000)))
    gateway=Obj(data=Obj(settings=Obj(shop_id="456")),receipt_payment=fetch)
    bot=AsyncMock()
    async def run(pid):
        with closing(ledger.connect()) as db:
            await collect(db,await get_tx(pid),fetch)
            await browser_step(db,tx,gateway)
    await asyncio.gather(*(run(pid) for pid in [*orders,next(iter(orders))]))
    with closing(ledger.connect()) as db:
        states=[r[0] for r in db.execute("SELECT state FROM jobs")]
        assert states==["document"]*count, states
        assert db.execute("SELECT count(*) FROM browser_attempts").fetchone()[0]==count
        for _ in orders:
            await follow_up(db,tx,gateway,"simulation")
        await flush(db,tx,users,bot,999)
        await flush(db,tx,users,bot,999)
        assert bot.send_message.await_count==count
        links={c.kwargs["chat_id"]:c.kwargs["reply_markup"].inline_keyboard[0][0].url
               for c in bot.send_message.await_args_list}
        assert links=={uid+1000:ledger.receipt_url("000000000000","demo"+pid.hex)
                       for pid,uid in orders.items()}
        assert db.execute("SELECT count(*) FROM jobs WHERE state='sent'").fetchone()[0]==count
    print("OK · concurrent payments",count,"plus duplicate, isolated delivery")


async def main():
    assert os.environ["NPD_BRIDGE"]=="simulation" and __debug__
    for i in range(int(os.getenv("SIM_BATCHES","1"))):
        with tempfile.TemporaryDirectory() as tmp:
            await burst(Path(tmp))
        if os.getenv("SIM_BATCHES"):
            print("round",i+1,flush=True)
            await asyncio.sleep(4)
    if os.getenv("SIM_BATCHES"):
        return
    for mode,amount in [("normal","199.00"),("normal","1799.00"),("pause","555.00"),("mismatch","555.00"),("refund","999.00")]:
        with tempfile.TemporaryDirectory() as tmp:
            await scenario(mode,amount,Path(tmp))
    print("OK · Firefox → Caddy → проверка оплаты → кнопка чека, пауза, возврат")


asyncio.run(main())
