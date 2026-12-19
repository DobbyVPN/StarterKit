from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText

from src.core import branding
from src.core.enums import Locale
from src.infrastructure.services import owner_notices as notices
from src.infrastructure.services.notification import NotificationService
from src.telegram.routers.extra.notification import on_inline_help
from src.telegram.widgets.banner import screen_banner


def test_private_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notices, "ROOT", tmp_path)
    key = "event-bot.startup"
    assert not notices.enabled(key, 1, 1, Locale.RU)
    (tmp_path / "ru").mkdir()
    (tmp_path / "ru" / "owner.ftl").touch()
    assert notices.enabled(key, 1, 1, Locale.RU)
    assert not notices.enabled(key, 1, 2, Locale.RU)
    assert not notices.enabled(key, 1, 1, Locale.EN)
    assert not notices.enabled("event-error.general", 1, 1, Locale.RU)


@pytest.fixture
def service() -> notices.OwnerNotices:
    bot = Mock(
        id=42,
        send_message=AsyncMock(return_value=Mock(message_id=7)),
        edit_message_text=AsyncMock(return_value=True),
    )
    redis = AsyncMock()
    redis.get.return_value = None
    return notices.OwnerNotices(bot, redis, 100, Mock(get=lambda key, **kwargs: key))


async def test_restart(service):
    await service.send("event-bot.shutdown", {}, False)
    service.redis.set.assert_awaited_once_with("owner-notices:42:100:stop", "7", ex=90)
    service.redis.get.return_value = "7"
    await service.send("event-bot.startup", {}, False)
    assert service.bot.send_message.await_count == 1
    args = service.bot.edit_message_text.await_args.kwargs
    assert (args["chat_id"], args["message_id"], args["text"]) == (100, 7, "owner-restart")


async def test_deleted_stop_fallback(service):
    service.redis.get.return_value = "7"
    service.bot.edit_message_text.side_effect = TelegramBadRequest(
        method=EditMessageText(text="test"), message="deleted"
    )
    await service.send("event-bot.startup", {}, False)
    assert service.bot.send_message.await_args.kwargs["text"] == "owner-startup"


async def test_inline_help(service):
    await service.send("event-bot.inline-mode-disabled", {}, True)
    args = service.bot.send_message.await_args.kwargs
    help_btn, close = args["reply_markup"].inline_keyboard[0]
    assert help_btn.callback_data == notices.HELP_CALLBACK and close.text == "owner-close"
    service.redis.set.assert_awaited_once_with("owner-notices:42:100:inline", "7", ex=86400)
    service.redis.get.return_value = "7"
    await service.send("event-bot.inline-mode-disabled", {}, True)
    assert service.bot.send_message.await_count == 1
    cb = AsyncMock()
    await on_inline_help(cb)
    assert cb.answer.await_args.kwargs["show_alert"] and "BotFather" in cb.answer.await_args.args[0]


async def test_no_cache(service):
    service.redis.get.side_effect = TimeoutError
    await service.send("event-bot.startup", {}, False)
    assert service.bot.send_message.await_args.kwargs["text"] == "owner-startup"


def test_banners():
    assert screen_banner("home", {"sub_state": "ACTIVE"}) == "subscription"
    assert screen_banner("home", {"sub_state": "EXPIRED"}) == "renew"
    assert screen_banner("home", {"sub_state": "PAUSED"}) == "support"
    assert screen_banner("home", {"admin_view": True, "sub_state": "ACTIVE"}) == "admin"
    assert screen_banner("home", {}) == "welcome"
    for state in ("success", "trial"):
        assert screen_banner(state, {"key_issued": True}) == "ready"
        assert screen_banner(state, {"key_issued": False}) == "key-issuing"
    assert screen_banner("success", {"key_issued": True, "purchase_type": "RENEW"}) == "renew"


@pytest.mark.parametrize("enabled,failed", [(True, False), (True, True), (False, False)])
async def test_ready_banner_keeps_key_and_keyboard(tmp_path, monkeypatch, enabled, failed):
    monkeypatch.setattr(branding, "ROOT", tmp_path)
    monkeypatch.setenv("BOT_THEME", "cards")
    path = tmp_path / "banners" / "ru" / "ready.png"
    path.parent.mkdir(parents=True)
    path.touch()
    service = Mock(bot=AsyncMock())
    service.config.bot.use_banners = enabled
    if failed:
        service.bot.send_photo.side_effect = TelegramBadRequest(
            method=Mock(), message="invalid photo"
        )
    markup = Mock()
    await NotificationService._send_text(
        service, 42, Locale.RU, "ntf-subscription.key-ready", "test-key", {"reply_markup": markup}
    )
    assert service.bot.send_photo.await_count == int(enabled)
    if enabled and not failed:
        service.bot.send_message.assert_not_awaited()
        args = service.bot.send_photo.await_args.kwargs
        assert args["caption"] == "test-key"
    else:
        args = service.bot.send_message.await_args.kwargs
        assert args["text"] == "test-key"
    assert args["reply_markup"] is markup
