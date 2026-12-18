from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Chat, InlineKeyboardMarkup
from aiogram_dialog.api.entities.events import EVENT_CONTEXT_KEY
from aiogram_dialog.manager.bg_manager import FakeChat
from cryptography.fernet import Fernet

from src.core.constants import CONFIG_KEY, CONTAINER_KEY, USER_KEY
from src.core.enums import Currency, PaymentGatewayType, PurchaseType, Role, TransactionStatus
from src.npd import cards, ledger
from src.npd.delivery import flush
from src.telegram import receipts as ui
from src.telegram.routers.subscription.dialog import success_payment
from src.telegram.states import Receipts


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("STARTERKIT_RECEIPTS", ledger.MODE)
    monkeypatch.setattr(ledger, "ROOT", tmp_path)
    cipher = Fernet(Fernet.generate_key())
    monkeypatch.setattr(cards, "cipher", lambda: cipher)
    ledger.initialize(tmp_path, "123")
    chat = Chat(id=1001, type="private")
    user = Obj(id=12, telegram_id=1001, role=Role.OWNER)
    manager = Obj(
        is_preview=lambda: False,
        dialog_data={},
        middleware_data={
            EVENT_CONTEXT_KEY: Obj(chat=chat),
            USER_KEY: user,
            CONFIG_KEY: Obj(bot=Obj(owner_id=1001)),
            CONTAINER_KEY: Mock(get=AsyncMock(return_value=Mock(get=lambda key, **kwargs: key))),
        },
        current_context=lambda: Obj(state=Receipts.ADMIN),
    )
    tx = Obj(
        payment_id=uuid4(),
        user_id=user.id,
        is_test=False,
        status=TransactionStatus.COMPLETED,
        currency=Currency.RUB,
        gateway_type=PaymentGatewayType.YOOKASSA,
        pricing=Obj(final_amount=Decimal("555.00")),
    )
    key = str(tx.payment_id)
    link = ledger.receipt_url("000000000000", "abcd12345")
    with closing(ledger.connect()) as db:
        ledger.record(db, key, "pending", "555.00", 90, datetime.now(timezone.utc).isoformat())
        ledger.change(db, key, "pending", "ready", receipt=link)
        yield Obj(
            db=db,
            manager=manager,
            chat=chat,
            user=user,
            key=key,
            link=link,
            tx=tx,
            transactions=Obj(get_by_payment_id=AsyncMock(return_value=tx)),
            users=Obj(get_by_id=AsyncMock(return_value=user)),
            bot=AsyncMock(),
        )


async def bind(c):
    data = {
        "receipt_id": c.key,
        "purchase_type": PurchaseType.NEW,
        "key_issued": True,
        "subscription_url": "https://example.invalid/secret",
    }
    keyboard = await success_payment.keyboard.render_keyboard(data, c.manager)
    markup = InlineKeyboardMarkup(inline_keyboard=keyboard)
    assert cards.marker(markup)[0] == c.key
    assert keyboard[0][0].copy_text.text == data["subscription_url"]
    assert keyboard[-2][0].text == "Чек формируется"
    msg = Obj(chat=c.chat, reply_markup=markup)
    await cards.show(AsyncMock(return_value=Obj(chat=c.chat, message_id=77)), c.bot, msg, None)
    return msg


async def test_edit_once_and_history_is_private(case):
    c = case
    await bind(c)
    assert b"secret" not in c.db.execute("SELECT payload FROM cards").fetchone()[0]
    for _ in range(2):
        await flush(c.db, c.transactions, c.users, c.bot, 1001)
    c.bot.send_message.assert_not_awaited()
    c.bot.edit_message_reply_markup.assert_awaited_once()
    kw = c.bot.edit_message_reply_markup.call_args.kwargs
    assert (kw["chat_id"], kw["message_id"]) == (1001, 77)
    keyboard = kw["reply_markup"].inline_keyboard
    assert keyboard[-2][0].url == c.link and "555 ₽" in keyboard[-2][0].text
    assert keyboard[0][0].copy_text.text == "https://example.invalid/secret"
    assert ui.buyer_view(c.db, 1001, 0)[1][0][0].url == c.link
    assert not ui.buyer_view(c.db, 999, 0)[1]
    assert c.link.encode() not in c.db.execute("SELECT payload FROM archive").fetchone()[0]
    ledger.refund(c.db, c.key)
    assert not ui.buyer_view(c.db, 1001, 0)[1]


@pytest.mark.parametrize("reason", ["navigate", "deleted", "expired"])
async def test_fallback(case, reason):
    c = case
    await bind(c)
    if reason == "navigate":
        await cards.show(AsyncMock(), c.bot, Obj(chat=c.chat, reply_markup=None), None)
    if reason == "expired":
        with c.db:
            c.db.execute("UPDATE cards SET expiry=0")
    if reason == "deleted":
        c.bot.edit_message_reply_markup.side_effect = TelegramBadRequest(
            method=Mock(), message="message not found"
        )
    await flush(c.db, c.transactions, c.users, c.bot, 1001)
    c.bot.send_message.assert_awaited_once()
    assert c.bot.send_message.call_args.kwargs["chat_id"] == 1001
    if reason != "deleted":
        c.bot.edit_message_reply_markup.assert_not_awaited()


async def test_permissions_and_aggregation(case, monkeypatch):
    c = case
    ledger.change(c.db, c.key, "ready", "delivery")
    overview = await ui.receipt_data(c.manager)
    assert "555 ₽" in overview["body"] and "22,20 ₽" in overview["body"]
    c.manager.dialog_data.update(view="detail", order=c.key)
    action = ui.Actions("rc")
    callback = AsyncMock()
    retry = "retry" + c.tx.payment_id.hex
    for role, chat, mode in [
        (Role.ADMIN, 1001, ledger.MODE),
        (Role.OWNER, -1001, ledger.MODE),
        (Role.OWNER, 1001, "off"),
    ]:
        c.user.role = role
        c.manager.middleware_data[EVENT_CONTEXT_KEY].chat = Chat(id=chat, type="private")
        monkeypatch.setenv("STARTERKIT_RECEIPTS", mode)
        assert not ui.allowed(c.manager, True)
        assert not (await ui.receipt_data(c.manager))["rows"]
        await action._process_item_callback(callback, retry, None, c.manager)
    callback.answer.assert_not_awaited()
    monkeypatch.setenv("STARTERKIT_RECEIPTS", ledger.MODE)
    assert ui.allowed(c.manager, True)
    await action._process_item_callback(callback, retry, None, c.manager)
    assert c.db.execute("SELECT state FROM jobs").fetchone()[0] == "ready"
    assert c.db.execute("SELECT receipt FROM jobs").fetchone()[0] == c.link


async def test_disabled_no_placeholder(case, monkeypatch):
    monkeypatch.delenv("STARTERKIT_RECEIPTS")
    assert not ui.allowed(case.manager, False)
    assert not await ui.Waiting("npdwait").render_keyboard({"receipt_id": case.key}, case.manager)


async def test_ready_before_card_and_after_refund(case):
    c = case
    await flush(c.db, c.transactions, c.users, c.bot, 1001)
    msg = await bind(c)
    assert msg.reply_markup.inline_keyboard[-2][0].url == c.link
    assert not c.db.execute("SELECT 1 FROM cards").fetchone()
    ledger.refund(c.db, c.key)
    assert not c.db.execute("SELECT 1 FROM archive").fetchone()


async def test_owner_history_and_foreign_actor(case):
    c = case
    await bind(c)
    await flush(c.db, c.transactions, c.users, c.bot, 1001)
    assert not c.db.execute("SELECT 1 FROM cards").fetchone()
    for view in ("main", "history", "detail", "tax", "issues"):
        c.manager.dialog_data.update(view=view, order=c.key)
        page = await ui.receipt_data(c.manager)
        assert page["rows"] and c.link not in str(page)
    c.manager.middleware_data[EVENT_CONTEXT_KEY].user = Obj(id=1002)
    assert not ui.allowed(c.manager, True)
    assert not ui.allowed(c.manager, False)


async def test_background_payment_redirect(case):
    c = case
    c.chat = FakeChat(id=1001, type="")
    event = c.manager.middleware_data[EVENT_CONTEXT_KEY]
    event.chat = c.chat
    event.user = Obj(id=1001)
    await bind(c)
    await flush(c.db, c.transactions, c.users, c.bot, 1001)
    c.bot.edit_message_reply_markup.assert_awaited_once()
    c.bot.send_message.assert_not_awaited()
    event.chat = FakeChat(id=-1001, type="")
    assert not ui.allowed(c.manager, False)
