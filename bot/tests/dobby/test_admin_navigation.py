from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from adaptix import Retort
from aiogram.exceptions import TelegramNetworkError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram_dialog.api.entities.events import EVENT_CONTEXT_KEY

from src.__version__ import __version__
from src.application.dto import TelegramUserDto
from src.application.dto.settings import SettingsDto
from src.core.branding import ROOT
from src.core.constants import CONFIG_KEY, CONTAINER_KEY, USER_KEY
from src.core.enums import AccessMode, Locale, Role
from src.infrastructure.services.i18n import LayeredFileStorage
from src.infrastructure.services.translator import TranslatorRunnerImpl
from src.telegram import receipts
from src.telegram.message_manager import MessageManager, MessageManagerProtocol
from src.telegram.routers.dashboard.access import dialog, getters
from src.telegram.routers.dashboard.dialog import dashboard
from src.telegram.routers.dashboard.remnashop.dialog import remnashop
from src.telegram.routers.menu import handlers
from src.telegram.routers.menu.dialog import overview
from src.telegram.states import MainMenu, Receipts


def manager():
    storage = LayeredFileStorage(Path("assets/translations"), Path("missing"))
    storage._locales_map = {"ru": ("ru",)}
    translator = TranslatorRunnerImpl(storage.get_translators_for_language("ru"), Retort())
    user = TelegramUserDto(id=4, telegram_id=19, name="A", role=Role.OWNER)
    return SimpleNamespace(
        dialog_data={},
        start_data=None,
        switch_to=AsyncMock(),
        middleware_data={
            USER_KEY: user,
            CONTAINER_KEY: SimpleNamespace(get=AsyncMock(return_value=translator)),
            EVENT_CONTEXT_KEY: SimpleNamespace(
                chat=SimpleNamespace(type="private", id=19), user=SimpleNamespace(id=19)
            ),
        },
    )


async def test_navigation():
    m = manager()
    await handlers.on_overview(Mock(), Mock(), m)
    m.switch_to.assert_awaited_once_with(MainMenu.OVERVIEW)
    for i in [2, 0, 1, 1]:
        await handlers.select_period(Mock(), overview.find(f"period{i}"), m)
        assert m.dialog_data["period"] == i
        periods, back = await overview.keyboard.render_keyboard({"period": i}, m)
        assert periods[i].style == "primary"
        assert back[0].callback_data == "back_summary"


async def test_access_controls():
    m = manager()
    settings = SettingsDto()
    container = SimpleNamespace(
        get=AsyncMock(return_value=SimpleNamespace(get=AsyncMock(return_value=settings)))
    )
    for mode in AccessMode:
        settings.access.mode = mode
        data = await getters.access_getter(dialog_manager=m, dishka_container=container)
        rows = await dialog.access.keyboard.render_keyboard(data, m)
        labels = " ".join(b.text for row in rows for b in row)
        assert "Условия входа" in labels
        if mode == AccessMode.RESTRICTED:
            assert "Завершить техработы" in labels and "Закрыть регистрацию" not in labels
        else:
            assert "Отключить платежи" in labels and "Закрыть регистрацию" in labels
    for enabled in (False, True):
        settings.requirements.rules_required = enabled
        data = await getters.conditions_getter(dialog_manager=m, dishka_container=container)
        text = await dialog.conditions.text.render_text(data, m)
        assert "Условия входа" in text
        assert ("один раз" in text) == enabled
        rows = await dialog.conditions.keyboard.render_keyboard(data, m)
        assert [r[0].callback_data for r in rows] == ["rules_edit", "rules", "channel_edit", "back"]


async def test_network_retry_restores_missing_keyboard(monkeypatch):
    edit = AsyncMock(
        side_effect=[
            TelegramNetworkError(method=Mock(), message="timeout"),
            SimpleNamespace(chat=SimpleNamespace(id=19), message_id=4, reply_markup=None),
        ]
    )
    monkeypatch.setattr(MessageManagerProtocol, "edit_message", edit)
    bot = AsyncMock()
    markup = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Назад", callback_data="back")]]
    )
    new = SimpleNamespace(reply_markup=markup, protect_content=False, business_connection_id=None)
    await MessageManager().edit_message(bot, new, SimpleNamespace(has_protected_content=False))
    assert edit.await_count == 2
    bot.edit_message_reply_markup.assert_awaited_once_with(
        chat_id=19, message_id=4, business_connection_id=None, reply_markup=markup
    )
    bot.send_message.assert_not_called()


async def test_overview_private_on_every_render(monkeypatch):
    m = manager()
    store = AsyncMock()
    store.is_on.return_value = False
    container = SimpleNamespace(get=AsyncMock(return_value=store))
    snapshot = AsyncMock(
        return_value='{"total":7,"trial":0,"active":1,"timezone":"Europe/Moscow","rows":[[1,2,19900,0,0,0]]}'
    )
    monkeypatch.setattr(handlers, "snapshot", snapshot)

    async def render():
        return await handlers.overview_getter(dialog_manager=m, dishka_container=container)

    assert "199 ₽" in (await render())["body"]
    store.is_on.return_value = True
    assert (await render())["period"] == -1
    store.is_on.return_value = False
    m.middleware_data[EVENT_CONTEXT_KEY].chat.id = 20
    assert (await render())["period"] == -1
    snapshot.assert_awaited_once()


async def test_stats_banner_and_receipt_exit():
    m = manager()
    m.middleware_data[CONFIG_KEY] = SimpleNamespace(bot=SimpleNamespace(use_banners=True))
    m.middleware_data[USER_KEY].language = Locale.RU
    if (ROOT / "banners/ru/stats.png").is_file():
        media = await overview.media.render_media({}, m)
        assert media.path == ROOT / "banners/ru/stats.png"
    window = receipts.window(Receipts.ADMIN, "receipts")
    rows = await window.keyboard.render_keyboard({"rows": [], "exit": True}, m)
    assert rows[-1][0].callback_data == "leave"
    assert window.find("leave").state == MainMenu.MAIN


async def test_admin_windows_show_runtime_version_independently_of_build_tag():
    m = manager()
    for tag in (None, "", "v0.1.0", "dev", f"v{__version__}"):
        m.middleware_data[CONFIG_KEY] = SimpleNamespace(build=SimpleNamespace(tag=tag, commit=None))
        for window in (dashboard, remnashop):
            text = await window.text.render_text({"version": tag}, m)
            assert text.splitlines()[-1] == f"StarterKit v{__version__}"


async def test_admin_windows_show_only_a_valid_short_build_commit():
    m = manager()
    for commit, suffix in (
        ("", ""),
        ("unknown", ""),
        ("123abc", ""),
        ("deadbee<b>", ""),
        ("a" * 41, ""),
        ("123abcd", "+123abcd"),
        ("ABCDEF1" + "0" * 33, "+abcdef1"),
    ):
        m.middleware_data[CONFIG_KEY] = SimpleNamespace(
            build=SimpleNamespace(tag="v0.1.0", commit=commit)
        )
        for window in (dashboard, remnashop):
            text = await window.text.render_text({"version": "old"}, m)
            assert text.splitlines()[-1] == f"StarterKit v{__version__}{suffix}"
