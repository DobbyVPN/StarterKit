"""Settings the installer puts in .env, applied once to a fresh database.

The one-command installer asks for the YooKassa shop; the bot stores gateways in its database,
so on startup the YooKassa gateway is filled from .env if it has no shop yet. After that the
owner changes it in the bot, and .env no longer overrides it.
"""

import os
import re
import secrets
from decimal import Decimal
from typing import Optional

from loguru import logger
from pydantic import SecretStr

from src.application.common.dao import PaymentGatewayDao, SettingsDao
from src.application.common.uow import UnitOfWork
from src.application.dto.payment_gateway import YooKassaGatewaySettingsDto
from src.application.dto.plan import PlanDto, PlanDurationDto, PlanPriceDto
from src.core.enums import Currency, PaymentGatewayType, PlanType

from .config import DobbyConfig


async def apply_payment_gateway_from_env(
    config: DobbyConfig,
    uow: UnitOfWork,
    gateway_dao: PaymentGatewayDao,
    settings_dao: SettingsDao,
) -> bool:
    shop_id = config.yookassa_shop_id.strip()
    secret_key = config.yookassa_secret_key.get_secret_value().strip()
    if not shop_id or not secret_key:
        return False

    async with uow:
        gateway = await gateway_dao.get_by_type(PaymentGatewayType.YOOKASSA)
        if gateway is None or not isinstance(gateway.settings, YooKassaGatewaySettingsDto):
            return False
        if gateway.settings.shop_id:
            return False  # Configured already, in the bot or by an earlier start.

        gateway.settings.shop_id = shop_id
        gateway.settings.api_key = SecretStr(secret_key)
        gateway.currency = Currency.RUB
        gateway.is_active = True
        await gateway_dao.update(gateway)

        for other in await gateway_dao.get_active():
            if other.type != PaymentGatewayType.YOOKASSA:
                other.is_active = False
                await gateway_dao.update(other)

        settings = await settings_dao.get()
        settings.default_currency = Currency.RUB
        await settings_dao.update(settings)
        await uow.commit()

    mode = "test" if secret_key.startswith("test_") else "live"
    logger.info(f"YooKassa set up from the installer ({mode} shop), prices in rubles")
    return True


def first_plan() -> Optional[PlanDto]:
    """Optional one-time seed, committed with the first settings row."""
    days = os.getenv("DOBBY_FIRST_PLAN_DAYS", "")
    rub = os.getenv("DOBBY_FIRST_PLAN_RUB", "")
    if not days and not rub:
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,3}", days) or int(days) > 3650:
        raise ValueError("DOBBY_FIRST_PLAN_DAYS must be 1..3650")
    if not re.fullmatch(r"[1-9][0-9]{0,7}", rub):
        raise ValueError("DOBBY_FIRST_PLAN_RUB must be a positive whole RUB amount")
    price = PlanPriceDto(currency=Currency.RUB, price=Decimal(rub))
    return PlanDto(
        public_code=secrets.token_hex(4),
        name="VPN",
        type=PlanType.UNLIMITED,
        traffic_limit=0,
        device_limit=0,
        is_active=True,
        durations=[PlanDurationDto(days=int(days), prices=[price])],
    )
