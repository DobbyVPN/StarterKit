import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiogram.types import CallbackQuery, Chat, Message
from aiogram.types import User as Actor

from src.application.dto import TelegramUserDto
from src.core.branding import personalize
from src.core.enums import Role
from src.infrastructure.services import i18n
from src.telegram.routers.menu.handlers import change_period, overview_content, owner_chat


def test_names_are_independent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_BRAND_NAME", "Север VPN")
    monkeypatch.setenv("BOT_APP_NAME", "Client")
    assert personalize("[[service]] / [[app]]") == "Север VPN / Client"
    monkeypatch.setenv("BOT_BRAND_NAME", "<b>unsafe</b>")
    assert personalize("[[service]]") == "VPN"


def test_layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(i18n, "ROOT", tmp_path / "brand")
    monkeypatch.setenv("BOT_BRAND_NAME", "Север VPN")
    for folder, text in (
        ("default", "a = A\nb = B\nc = C"),
        ("local", "a = local\nb = local"),
        ("brand", "a = [[service]]"),
    ):
        path = tmp_path / folder / "ru"
        path.mkdir(parents=True)
        (path / "custom.ftl").write_text(text)
    storage = i18n.LayeredFileStorage(tmp_path / "local", tmp_path / "default")
    storage._locales_map = {"ru": ("ru",)}
    layers = storage.get_translators_for_language("ru")
    assert [layer.get("a") for layer in layers] == ["Север VPN", "local", "A"]
    assert layers[1].get("b") == "local"
    assert layers[2].get("c") == "C"


def test_overview_period_money() -> None:
    raw = json.dumps(
        {
            "total": 80,
            "active": 51,
            "trial": 4,
            "timezone": "Europe/Moscow",
            "rows": [[0] * 6, [7, 3, 109912, 18050, 1, 2], [0] * 6],
        }
    )
    text = overview_content(raw, 1)
    assert "1 099,12 ₽" in text and "180,50 ₽" in text
    assert "◆" not in text and "МСК" in text
    assert "7 дней" in text


def callback(chat_id: int = 19, sender: int = 19, kind: str = "private") -> CallbackQuery:
    return CallbackQuery(
        id="1",
        data="overview:1",
        chat_instance="i",
        from_user=Actor(id=sender, is_bot=False, first_name="A"),
        message=Message(message_id=3, date=1, chat=Chat(id=chat_id, type=kind)),
    )


def test_stats_are_private_to_owner() -> None:
    owner = TelegramUserDto(telegram_id=19, name="A", role=Role.OWNER)
    assert owner_chat(callback(), owner)
    assert not owner_chat(callback(sender=15), owner)
    assert not owner_chat(callback(chat_id=17), owner)
    assert not owner_chat(callback(kind="group"), owner)
    assert not owner_chat(callback(), TelegramUserDto(telegram_id=19, name="A", role=Role.USER))


async def test_owner_in_customer_mode_cannot_open_old_stats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = TelegramUserDto(id=4, telegram_id=19, name="A", role=Role.OWNER)
    answer = AsyncMock()
    monkeypatch.setattr(CallbackQuery, "answer", answer)
    mode = AsyncMock()
    mode.is_on.return_value = True
    summary = AsyncMock()
    await change_period(callback(), owner, summary, mode)
    answer.assert_awaited_once()
    assert not summary.mock_calls


def test_overview_customer_periods() -> None:
    raw = json.dumps(
        {
            "total": 80,
            "active": 51,
            "trial": 4,
            "timezone": "Europe/Moscow",
            "rows": [[0] * 6] * 3,
            "cohorts": [[1, 1, 0, 0, 0, 0], [7, 6, 5, 4, 3, 2], [9, 8, 7, 6, 5, 4]],
        }
    )
    today = overview_content(raw, 0)
    assert "Подключились" not in today and "Загрузили" not in today
    assert "Оплатили — 0\nПродлили — 0" in today
    assert "Возвраты из выручки не вычтены" not in today
    assert "Получили пробный доступ — 1" in today
    week = overview_content(raw, 1)
    assert "Подключились к VPN — 4" in week
    assert "Оплатили — 3\nПродлили — 2" in week
    assert "Получили пробный доступ — 8" in overview_content(raw, 2)
