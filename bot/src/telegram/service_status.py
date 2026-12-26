"""Effective customer access and the latest approved monitor report."""

import os
from html import escape

from redis.asyncio import Redis

from src.application.dto.settings import AccessSettingsDto
from src.core.branding import personalize
from src.core.enums import AccessMode
from src.core.seller import manual, owner_only, requests_enabled
from src.infrastructure.dobby.health import dashboard, extended
from src.monitoring.route import activation, approval_key, configured
from src.monitoring.status import status_key


def access_summary(access: AccessSettingsDto) -> str:
    if owner_only():
        return (
            "🔒 Бот доступен только владельцу.\n"
            "Откройте /start, чтобы добавить пользователя без Telegram "
            "или управлять доступом."
        )
    if manual():
        policy = "Заявки открыты." if requests_enabled() else "Приём заявок отключён."
        return f"🔑 Доступ выдаёт администратор. {policy}\n/start — управление доступом."
    maintenance = access.mode == AccessMode.RESTRICTED
    mode = "Меню бота доступно клиентам"
    if maintenance:
        mode = "Техработы — клиентам закрыт вход в бот"
    elif access.storefront:
        mode = "Только просмотр тарифов"
    registration = "закрыта"
    if access.can_register():
        registration = (
            "по приглашению или рекламной ссылке"
            if access.mode == AccessMode.INVITED
            else "открыта для всех"
        )
    pay = access.payments_allowed and not maintenance and not access.storefront
    lines = [
        f"[[icon:settings|⚙️]] <b>{mode}</b>",
        f"[[icon:invite|👤]] Регистрация — {registration}",
        "[[icon:pay|💳]] Платежи — " + ("разрешены" if pay else "отключены"),
    ]
    if access.storefront or maintenance:
        lines.append("[[icon:gift|🎁]] Пробный доступ — отключён")
    return personalize("\n".join(lines))


async def monitor_status(redis: Redis, bot_id: int, owner: int) -> str:
    if os.getenv("DOBBY_MONITOR_ENABLED") != "1":
        return "Модуль отключён"
    try:
        plan = configured(owner, bot_id)
        session = activation(plan, await redis.get(approval_key(bot_id)))
        if session is None:
            return "Уведомления отключены"
        data = await redis.get(status_key(plan, session))
        if not data:
            data = "Маршрут подтверждён. Свежей сводки пока нет."
        report = data.decode() if isinstance(data, bytes) else data
        if extended():
            try:
                report += "\n" + await dashboard(redis)
            except Exception:
                report += "\nСводка по выдаче и серверу временно недоступна"
        return escape(report)
    except Exception:
        return "Не удалось получить состояние мониторинга"
