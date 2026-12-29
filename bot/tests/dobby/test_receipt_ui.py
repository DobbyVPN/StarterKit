import asyncio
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
from src.infrastructure.dobby.key_delivery import key_ready_keyboard
from src.npd import cards, ledger
from src.npd.delivery import flush, notify_owner
from src.telegram import receipts as ui
from src.telegram.routers.extra.payment_check import checking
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
    assert keyboard[-2][0].text == "Статус чека"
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
    assert keyboard[-2][0].url == c.link and keyboard[-2][0].text == "Чек"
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


async def test_emergency_owner_only_and_stale_resume(case, monkeypatch):
    c = case
    action = ui.Actions("rc")
    callback = Obj(answer=AsyncMock(), from_user=Obj(id=1001))

    async def click(data):
        await action._process_item_callback(callback, data, None, c.manager)

    page = await ui.receipt_data(c.manager)
    assert page["rows"][-1][0].callback_data == "rc:pause"
    assert page["rows"][-1][0].style == "danger"
    callback.from_user.id = 2222
    await click("pause")
    callback.from_user.id = 1001
    c.user.role = Role.ADMIN
    await click("pause")
    c.user.role = Role.OWNER
    monkeypatch.setenv("STARTERKIT_RECEIPTS", "off")
    await click("pause")
    monkeypatch.setenv("STARTERKIT_RECEIPTS", ledger.MODE)
    assert ledger.control(c.db)[:2] == (0, 0)
    await click("pause")
    await click("pause")
    assert ledger.control(c.db)[:2] == (1, 1)
    assert "остановлена" in (await ui.receipt_data(c.manager))["body"]
    await click("confirm1")
    assert ledger.control(c.db)[0]
    await click("resume1")
    assert "только для новых" in (await ui.receipt_data(c.manager))["body"].lower()
    await click("confirm1")
    assert ledger.control(c.db)[:2] == (0, 2)
    await click("pause")
    await click("resume1")
    await click("confirm1")
    assert ledger.control(c.db)[:2] == (1, 3)


@pytest.mark.parametrize("status", ["unknown", "refund", "check", "auth", "invalid", "held"])
async def test_owner_alert_is_private_once_per_state(case, status):
    c = case
    ledger.change(c.db, c.key, "ready", status)
    for owner in (-20, 0, None, True, 999, 999):
        await flush(c.db, c.transactions, c.users, c.bot, owner)
    c.bot.send_message.assert_awaited_once()
    kw = c.bot.send_message.call_args.kwargs
    assert kw["chat_id"] == 999 and kw["protect_content"]
    assert c.key[-8:].upper() in kw["text"] and c.key not in kw["text"]
    assert c.link not in kw["text"] and "Требуют внимания" in kw["text"]


async def test_interrupted_alert_and_issuer_recovery(case):
    c = case
    ledger.change(c.db, c.key, "ready", "issuing")
    with c.db:
        c.db.execute("UPDATE jobs SET changed=0")
    c.bot.send_message.side_effect = [TimeoutError(), None]
    await flush(c.db, c.transactions, c.users, c.bot, 999)
    assert tuple(c.db.execute("SELECT state,notified FROM jobs").fetchone()) == ("unknown", 0)
    with c.db:
        c.db.execute("UPDATE jobs SET notified=-1")
    for _ in range(2):
        await flush(c.db, c.transactions, c.users, c.bot, 999)
    assert c.bot.send_message.await_count == 2
    assert c.db.execute("SELECT notified FROM jobs").fetchone()[0] == 1


async def test_two_workers_and_active_alert_lease(case):
    c = case
    ledger.change(c.db, c.key, "ready", "unknown")
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(**kwargs):
        started.set()
        await release.wait()

    c.bot.send_message.side_effect = delayed
    task = asyncio.create_task(notify_owner(c.db, c.bot, 999))
    await asyncio.wait_for(started.wait(), 2)
    try:
        with closing(ledger.connect()) as other:
            await notify_owner(other, c.bot, 999)
    finally:
        release.set()
        await task
    c.bot.send_message.assert_awaited_once()


async def test_stop_hides_pending_marker_and_preserves_delivery(case):
    c = case
    ledger.set_pause(c.db, True)
    new = str(uuid4())
    ledger.record(c.db, new, "pending")
    assert not await ui.Waiting("npdwait").render_keyboard({"receipt_id": new}, c.manager)
    await flush(c.db, c.transactions, c.users, c.bot, 999)
    assert c.db.execute("SELECT state FROM jobs WHERE payment=?", (c.key,)).fetchone()[0] == "sent"
    assert c.db.execute("SELECT state FROM jobs WHERE payment=?", (new,)).fetchone()[0] == "held"


async def test_pending_key_keeps_download_and_receipt_status(case):
    data = {
        "receipt_id": case.key,
        "purchase_type": PurchaseType.NEW,
        "key_issued": False,
        "subscription_url": "https://example.invalid/secret",
    }
    keyboard = await success_payment.keyboard.render_keyboard(data, case.manager)
    flat = [b for row in keyboard for b in row]
    assert not any(b.copy_text for b in flat)
    assert any("download_dobby" in (b.callback_data or "") for b in flat)
    assert any(b.text == "Статус чека" for b in flat)


async def test_unknown_receipt_does_not_promise_issuance(case):
    await bind(case)
    ledger.change(case.db, case.key, "ready", "unknown")
    cb = Obj(from_user=Obj(id=case.chat.id), answer=AsyncMock())
    await ui.Waiting("npdwait")._process_item_callback(cb, case.key, None, case.manager)
    assert "Повторно платить не нужно" in cb.answer.await_args.args[0]


async def test_progress_removed_even_when_gateway_fails():
    progress = Obj(delete=AsyncMock())
    message = Obj(chat=Obj(type="private"), answer=AsyncMock(return_value=progress))
    with pytest.raises(RuntimeError):
        async with checking(message):
            assert "Проверяем оплату" in message.answer.await_args.args[0]
            progress.delete.assert_not_awaited()
            raise RuntimeError
    progress.delete.assert_awaited_once()


async def test_progress_failure_does_not_cancel_check():
    message = Obj(
        chat=Obj(type="private"),
        answer=AsyncMock(side_effect=TelegramBadRequest(method=Mock(), message="failed")),
    )
    async with checking(message):
        message.answer.assert_awaited_once()


def test_key_ready_actions():
    key = "https://example.invalid/secret"
    rows = key_ready_keyboard(key).inline_keyboard
    assert rows[0][0].copy_text.text == key
    assert rows[0][0].icon_custom_emoji_id is None
    assert rows[1][0].text == "btn-menu.download"
    assert not any(b.copy_text for row in key_ready_keyboard(key * 12).inline_keyboard for b in row)


def test_pause_warning_only_when_paused(case):
    text, keys = ui.admin_view(case.db, {})
    assert "Аварийная пауза" not in text and "Автовыдача остановлена" not in text
    assert keys[-1][0].text == "Остановить автовыдачу"
    ledger.set_pause(case.db, True)
    text, keys = ui.admin_view(case.db, {})
    assert "Автовыдача остановлена" in text
    assert keys[-1][0].text == "Возобновить автовыдачу"


@pytest.mark.parametrize("failed", [True, False])
async def test_payment_photo_and_text_fallback(tmp_path, failed):
    banner = tmp_path / "payment-check.png"
    progress = Obj(delete=AsyncMock())
    message = Obj(
        chat=Obj(type="private"),
        answer=AsyncMock(return_value=progress),
        answer_photo=AsyncMock(return_value=progress),
    )
    if failed:
        message.answer_photo.side_effect = OSError()
    async with checking(message, banner):
        assert message.answer_photo.await_args.args[0].path == banner
        assert message.answer.await_count == int(failed)
    progress.delete.assert_awaited_once()


async def test_month_comparison(case, monkeypatch):
    first = 2025 * 12 + 9
    now = first + 3
    monkeypatch.setattr(ui, "month_bounds", lambda db: (first, now))
    with case.db:
        case.db.execute("UPDATE jobs SET paid='2025-12-31T21:00:00+00:00',state='sent'")
    for status in ("ready", "refund", "sandbox"):
        ledger.record(case.db, str(uuid4()), status, "199.00", 30, "2025-12-31T20:59:59+00:00")
    manager = case.manager
    manager.dialog_data.update(month=now - 1)
    main = await ui.receipt_data(manager)
    assert any(b.callback_data == "rc:months" for row in main["rows"] for b in row)
    action = ui.Actions("rc")

    async def click(data):
        await action._process_item_callback(AsyncMock(), data, None, manager)
        return await ui.receipt_data(manager)

    page = await click("months")
    jan, dec = page["body"].split("Декабрь 2025")
    assert "Январь 2026" in jan and "555 ₽" in jan and "22,20 ₽" in jan and "1 из 1" in jan
    assert "199 ₽" in dec and "7,96 ₽" in dec and "0 из 2" in dec
    assert "Ноябрь 2025" in dec and "Октябрь" not in dec
    assert page["rows"][0][0].callback_data == "rc:p1"
    older = await click("p1")
    assert "Октябрь 2025" in older["body"] and "0 ₽" in older["body"]
    assert older["rows"][0][0].callback_data == "rc:p0"
    assert (await click("p0"))["body"] == page["body"]
    assert (await click("main"))["body"] == main["body"]
    case.user.role = Role.USER
    assert not (await click("months"))["rows"]
    assert manager.dialog_data["view"] == "main"
