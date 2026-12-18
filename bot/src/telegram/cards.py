"""Native Telegram photos. Only presentation fields reach the image renderer."""

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import date as calendar_date
from io import BytesIO
from typing import Any

from aiogram.enums import ContentType
from aiogram_dialog.api.entities import MediaAttachment
from loguru import logger
from PIL import Image, ImageDraw, ImageFont

from src.core.branding import cards_enabled, label, palette


@dataclass(frozen=True)
class Card:
    title: str
    subtitle: str = ""
    tag: str = ""
    fraction: float | None = None
    metrics: tuple[tuple[str, str], ...] = ()


def days_text(days: int) -> str:
    suffix = "дней"
    if days % 100 not in range(11, 15):
        if days % 10 == 1:
            suffix = "день"
        elif days % 10 in (2, 3, 4):
            suffix = "дня"
    return f"{days} {suffix}"


def active_card(data: dict[str, Any]) -> Card:
    if data.get("is_unlimited"):
        return Card("Бессрочная подписка", "Ограничений по сроку нет", "Активна")
    left = max(0, int(data.get("days_left", 0)))
    duration = int(data.get("term_days") or 0)
    date = str(data.get("expire_date") or "")
    try:
        until = calendar_date.fromisoformat("-".join(reversed(date.split("."))))
        months = (
            "января февраля марта апреля мая июня июля августа сентября октября ноября декабря"
        ).split()
        date = f"{until.day} {months[until.month - 1]}"
        if left >= 365:
            date += f" {until.year}"
    except ValueError:
        pass
    return Card(
        days_text(left),
        f"Подписка до {date}" if date else "",
        "Пробная" if data.get("is_trial") else "Активна",
        left / duration if duration >= left and duration else None,
    )


def checkout_card(data: dict[str, Any]) -> Card:
    if data.get("is_free"):
        return Card("Бесплатно", "Подтвердите получение подписки")
    if data.get("client_view_blocked"):
        return Card("Просмотр заказа", "Оплата в режиме клиента отключена")
    if not data.get("url"):
        return Card("Ваш заказ", "Проверьте условия подписки")
    amount = f"{data['final_amount']} {data['currency']}"
    return Card(amount, "К оплате за подписку")


ADMIN_CARDS = {
    "receipts": Card("Чеки и налоги", "Статус и история чеков", "Админка"),
    "dashboard": Card("Управление", "Настройки и статистика", "Админка"),
    "statistics": Card("Статистика", "Показатели сервиса", "Админка"),
    "access": Card("Доступ", "Правила и ограничения", "Админка"),
    "broadcast": Card("Рассылки", "Сообщения для пользователей", "Админка"),
    "promocodes": Card("Промокоды", "Условия и активации", "Админка"),
    "users": Card("Пользователи", "Поиск и управление доступом", "Админка"),
    "user": Card("Профиль", "Подписка и история пользователя", "Админка"),
    "settings": Card("Настройки", "Управление сервисом", "Админка"),
    "referral_settings": Card("Приглашения", "Условия и вознаграждения", "Админка"),
    "plan_settings": Card("Тарифы", "Сроки, цены и условия", "Админка"),
    "menu_editor": Card("Меню", "Кнопки и оформление", "Админка"),
    "extra": Card("Параметры", "Дополнительные настройки", "Админка"),
    "gateways": Card("Способы оплаты", "Настройки платёжных систем", "Админка"),
    "advertising": Card("Реклама", "Кампании и переходы", "Админка"),
    "backup": Card("Резервные копии", "Хранение и восстановление", "Админка"),
    "notifications": Card("Уведомления", "События и получатели", "Админка"),
    "payments": Card("Платежи", "История и способы оплаты", "Админка"),
    "catalog": Card("Тарифы и промокоды", "Условия подписки", "Админка"),
    "my_vpn": Card("Мой VPN", "Личная подписка", "Админка"),
    "gift_self": Card("Подписка для себя", "Выберите срок", "Админка"),
    "admins": Card("Администраторы", "Роли и права доступа", "Админка"),
    "transactions": Card("История платежей", "Операции пользователей", "Админка"),
}


def card_for(section: str, data: dict[str, Any]) -> Card | None:
    if section in ADMIN_CARDS:
        return ADMIN_CARDS[section]
    if section in {"storefront", "preview_order"} or (section == "none" and data.get("storefront")):
        return Card(
            "Тарифы" if section != "preview_order" else "Предпросмотр", "Оплата пока недоступна"
        )
    return _subscription_card(section, data)


def _subscription_card(section: str, data: dict[str, Any]) -> Card | None:
    if section == "invite":
        return Card("Пригласить друзей", "Поделитесь своей ссылкой")
    if section == "none":
        trial = int(data.get("free_trial_days") or 0)
        if trial > 0:
            name = " ".join(str(data.get("name") or "").split())[:36]
            return Card(
                f"Привет, {name}!" if name else "Попробуйте VPN",
                days_text(trial) + " бесплатно без привязки карты",
            )
        return Card("Подключите VPN", "Выберите срок подписки")
    if section == "active":
        return active_card(data)
    if section == "confirm":
        return checkout_card(data)
    if section == "success":
        if data.get("purchase_type") == "RENEW":
            return Card("Подписка продлена", "Повторная настройка не нужна")
        if data.get("key_issued"):
            return Card("Ключ готов", "Вставьте ключ в приложение")
        return Card("Готовим ключ", "Пришлём его сюда после проверки")
    return {
        "expired": Card("Подписка закончилась", "При продлении ключ сохранится"),
        "paused": Card("Подписка на паузе", "Обратитесь в поддержку"),
        "connect": Card("Как подключиться", "Настройка приложения"),
        "guide": Card("Как это работает", "От подписки до подключения"),
        "download": Card("Скачать приложение", "Выберите свою систему"),
        "mac": Card("Версия для Mac", "Выберите процессор вашего Mac"),
        "subscription": Card("Подписка", "Выберите действие"),
        "payment_method": Card("Способ оплаты", "Выберите подходящий вариант"),
        "failed": Card("Заказ не завершён", "Обратитесь в поддержку"),
        "promocode": Card("Промокод", "Скидки и бонусы"),
        "plans": Card("Выберите тариф", "Сравните доступные варианты"),
        "duration": Card("Выберите срок", "Разовый платёж без автопродления"),
        "admin": Card("Обзор бота", "Управление сервисом", "Админка"),
    }.get(section)


def overview_card(raw: str, index: int) -> Card:
    data = json.loads(raw)
    _, paid, amount, *_ = data["rows"][index]
    cash = f"{amount // 100:,}".replace(",", " ") + (f",{amount % 100:02d}" if amount % 100 else "")
    return Card(
        cash + " ₽",
        ("Выручка сегодня", "Выручка за 7 дней", "Выручка за 30 дней")[index],
        "Админка",
        metrics=(
            ("Пользователи", str(data["total"])),
            ("Подписки", str(data["active"])),
            ("Оплаты", str(paid)),
        ),
    )


def render(card: Card) -> bytes:
    bg, accent = palette()
    height = 576
    image = Image.new("RGB", (1080, height), bg)
    draw = ImageDraw.Draw(image, "RGBA")
    muted = "#b0b6bc" if bg == "#1c2024" else "#d2e0e6"

    def put(
        x: int, y: int, text: str, size: int, width: int, bold: bool = False, color: str = "#ffffff"
    ) -> None:
        face = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
        font = ImageFont.truetype(face, size)
        while font.getlength(text) > width and size > 32:
            size -= 2
            font = ImageFont.truetype(face, size)
        if font.getlength(text) > width:
            while text and font.getlength(text + "…") > width:
                text = text[:-1]
            text += "…"
        draw.text((x, y), text, font=font, fill=color, anchor="lt")

    put(66, 65, label("BOT_BRAND_NAME", "VPN"), 45, 645, True)
    if card.tag:
        tag_width = int(ImageFont.truetype("DejaVuSans.ttf", 39).getlength(card.tag))
        x = 1014 - tag_width
        draw.ellipse((x - 39, 70, x - 19, 90), fill=accent)
        put(x, 65, card.tag, 39, tag_width + 1)
    put(66, 184 if card.metrics else 232, card.title, 94, 948, True)
    put(66, 290 if card.metrics else 352, card.subtitle, 42, 948, color=muted)
    if card.metrics:
        for (title, value), x, width in zip(card.metrics, (66, 458, 788), (370, 310, 226)):
            put(x, 407, value, 54, width, True)
            put(x, 478, title, 35, width, color=muted)
    elif card.fraction is not None:
        draw.rounded_rectangle((66, 501, 1014, 513), 6, fill="#ffffff29")
        if card.fraction > 0:
            draw.rounded_rectangle(
                (66, 501, 66 + max(12, int(948 * card.fraction)), 513), 6, fill=accent
            )
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


async def photo(card: Card | None) -> bytes | None:
    if card is None or not cards_enabled():
        return None
    try:
        return await asyncio.to_thread(render, card)
    except Exception:
        logger.exception("Could not draw the card, keeping the text menu")
        return None


class CardMedia(MediaAttachment):
    def __init__(self, content: bytes) -> None:
        # aiogram-dialog indexes Telegram file IDs by media path. No files are written.
        super().__init__(
            type=ContentType.PHOTO, path="card-" + hashlib.sha256(content).hexdigest() + ".png"
        )
        self.content = content
