import hashlib
import json
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from aiogram.types import BufferedInputFile
from PIL import Image

from src.core.branding import cards_enabled, palette
from src.core.enums import BannerName, Locale
from src.telegram import cards
from src.telegram.message_manager import MessageManager
from src.telegram.widgets import banner


@pytest.mark.parametrize(
    ("n", "expected"),
    [(1, "1 день"), (3, "3 дня"), (11, "11 дней"), (21, "21 день"), (112, "112 дней")],
)
def test_day_label(n: int, expected: str) -> None:
    assert cards.days_text(n) == expected


def test_progress_does_not_invent_term() -> None:
    assert cards.active_card({"days_left": 24, "term_days": 30}).fraction == 0.8
    for data in ({"days_left": 31, "term_days": 30}, {"days_left": 24}, {"is_unlimited": True}):
        assert cards.active_card(data).fraction is None


def test_context_and_payment_status() -> None:
    assert "бесплатно" not in str(cards.card_for("none", {}))
    assert "7 дней бесплатно" in str(cards.card_for("none", {"free_trial_days": 7}))
    assert "Ключ готов" not in str(cards.card_for("success", {}))
    assert "Ключ готов" in str(cards.card_for("success", {"key_issued": True}))
    assert "продлена" in str(cards.card_for("success", {"purchase_type": "RENEW"}))
    assert "secret" not in str(
        cards.card_for("active", {"sub_key": "secret", "subscription_url": "secret"})
    )


async def test_theme_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOT_THEME", raising=False)
    assert cards_enabled()
    draw = Mock(side_effect=OSError("no font"))
    monkeypatch.setattr(cards, "render", draw)
    monkeypatch.setenv("BOT_THEME", "text")
    assert await cards.photo(cards.Card("Сервис")) is None
    draw.assert_not_called()
    monkeypatch.setenv("BOT_THEME", "cards")
    assert await cards.photo(cards.Card("Сервис")) is None
    draw.assert_called_once()


async def test_native_image_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_PALETTE", "forest")
    card = cards.active_card({"name": "Анна", "days_left": 24, "term_days": 30})
    photo = cards.render(card)
    image = Image.open(BytesIO(photo))
    assert image.size == (1080, 576)
    assert image.getpixel((1, 1)) == tuple(bytes.fromhex(palette()[0][1:]))
    attachment = cards.CardMedia(photo)
    source = await MessageManager().get_media_source(attachment, Mock())
    assert isinstance(source, BufferedInputFile) and source.data == photo
    assert attachment.path != cards.CardMedia(cards.render(cards.Card("Другое"))).path


def test_overview_with_cents() -> None:
    raw = json.dumps({"total": 80, "active": 51, "rows": [[0] * 6, [7, 3, 109912, 18050, 1, 2]]})
    card = cards.overview_card(raw, 1)
    assert card.title == "1 099,12 ₽"
    assert card.subtitle == "Выручка за 7 дней"
    assert Image.open(BytesIO(cards.render(card))).height == 576


def test_graphite_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOT_PALETTE", raising=False)
    assert palette() == ("#1c2024", "#83d6be")
    card = cards.active_card({"days_left": 24, "term_days": 30, "expire_date": "10.01.2027"})
    assert (card.title, card.subtitle) == ("24 дня", "Подписка до 10 января")
    image = Image.open(BytesIO(cards.render(card)))
    assert image.getpixel((800, 507)) == (131, 214, 190)
    assert image.getpixel((860, 507)) != (131, 214, 190)


def test_checkout_card_does_not_expose_link() -> None:
    data = {"url": "private-link", "final_amount": 199, "currency": "₽"}
    card = cards.card_for("confirm", data)
    assert card and card.title == "199 ₽" and "private-link" not in str(card)
    assert "отключена" in str(cards.card_for("confirm", dict(data, client_view_blocked=True)))
    assert "Бесплатно" in str(cards.card_for("confirm", {"is_free": True}))
    for section in ("mac", "subscription", "payment_method", "failed", "promocode"):
        assert cards.card_for(section, {}) is not None


def test_private_logo_never_used_as_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = tmp_path / "default.png"
    old.write_bytes(b"previous logo")
    monkeypatch.setattr(banner, "_LEGACY_LOGO", hashlib.sha256(old.read_bytes()).hexdigest())
    for name in BannerName:
        assert banner.get_banner(tmp_path, tmp_path, name, Locale.RU, Locale.RU) is None
    assert old.is_file()
    custom = tmp_path / "ru" / "dashboard.png"
    custom.parent.mkdir()
    custom.write_bytes(b"my image")
    result = banner.get_banner(tmp_path, tmp_path, BannerName.DASHBOARD, Locale.RU, Locale.EN)
    assert result and result[0] == custom


def test_generated_owner_and_invitation_cards() -> None:
    for section in cards.ADMIN_CARDS:
        card = cards.card_for(section, {})
        assert card and card.tag == "Админка"
    users = cards.card_for("users", {})
    invite = cards.card_for("invite", {"referral_url": "private"})
    assert users and users.title == "Пользователи"
    assert invite and not invite.tag and "private" not in str(invite)
    assert cards.render(invite) != cards.render(users)


@pytest.mark.parametrize("section", ["none", "storefront", "preview_order"])
def test_storefront_does_not_advertise_trial_or_payment(section: str) -> None:
    card = cards.card_for(section, {"storefront": True, "free_trial_days": 7})
    assert card and "Оплата пока недоступна" in str(card)
    assert "бесплатно" not in str(card)


def test_receipt_cards_keep_payment_state_and_private_data_separate() -> None:
    data = {"receipt_id": "private-order", "subscription_url": "private-key"}
    admin = cards.card_for("receipts", data)
    assert admin and admin.title == "Чеки и налоги"
    pending = cards.card_for("success", data)
    assert pending and pending.title == "Готовим ключ"
    ready = cards.card_for("success", {**data, "key_issued": True})
    assert ready and ready.title == "Ключ готов"
    assert "private-" not in repr((admin, pending, ready))
