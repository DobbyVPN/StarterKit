from unittest.mock import Mock

import pytest
from aiogram_dialog.widgets.text import Const

from src.core import branding
from src.core.enums import Locale
from src.infrastructure.services.notification import NotificationService
from src.telegram.keyboards import get_close_notification_button
from src.telegram.widgets.tg_emoji import EmojiButton, EmojiCopyText


async def test_theme_icon_button(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branding, "BUTTONS", {"btn-menu.buy": "pay"})
    monkeypatch.setattr(branding, "ICONS", {})
    text = Const("💳 Купить")
    monkeypatch.setattr(text, "key", "btn-menu.buy", raising=False)
    button = EmojiButton(text, id="buy")

    async def render():
        return (await button.render_keyboard({}, Mock()))[0][0]

    plain = await render()
    assert plain.text == "💳 Купить" and not plain.icon_custom_emoji_id
    assert branding.personalize("[[icon:pay|💳]]") == "💳"
    monkeypatch.setattr(branding, "ICONS", {"pay": "123"})
    custom = await render()
    assert custom.text == "Купить" and custom.icon_custom_emoji_id == "123"
    assert plain.callback_data == custom.callback_data
    assert branding.personalize("[[icon:pay|💳]]") == '<tg-emoji emoji-id="123">💳</tg-emoji>'


async def test_copy_icon_keeps_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branding, "BUTTONS", {"btn-connect.copy-key": "copy"})
    monkeypatch.setattr(branding, "ICONS", {"copy": "123"})
    label = Const("Скопировать ключ")
    monkeypatch.setattr(label, "key", "btn-connect.copy-key", raising=False)
    button = EmojiCopyText(text=label, copy_text=Const("example"))
    item = (await button.render_keyboard({}, Mock()))[0][0]
    assert item.icon_custom_emoji_id == "123"
    assert item.copy_text and item.copy_text.text == "example"


def test_static_icons_and_notification_keyboard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branding, "SYMBOLS", {"⚠": "warn", "❌": "close"})
    monkeypatch.setattr(branding, "ICONS", {"warn": "10", "close": "11", "status_warn": "12"})
    source = '⚠️ <a href="{ $url }">Условия</a> [[icon:close|❌]]'
    result = branding.personalize(branding.style_template(source))
    assert result.count("<tg-emoji") == 2 and 'emoji-id="12"' in result
    assert 'href="{ $url }"' in result

    service = object.__new__(NotificationService)
    monkeypatch.setattr(service, "_get_translated_text", Mock(return_value="❌ Закрыть"))
    original = get_close_notification_button()
    keyboard = service._get_default_keyboard(original)
    button = service._translate_keyboard_text(keyboard, Locale.RU).inline_keyboard[0][0]
    assert button.text == "Закрыть" and button.icon_custom_emoji_id == "11"
    assert button.callback_data == original.callback_data
    assert branding.button_icon("btn-test", "⚠️ Внимание") == ("Внимание", "10")
    assert branding.button_icon("", "❌ Имя") == ("❌ Имя", None)
    monkeypatch.setattr(branding, "ICONS", {})
    assert branding.personalize(branding.style_template(source)) == source.replace(
        "[[icon:close|❌]]", "❌"
    )
