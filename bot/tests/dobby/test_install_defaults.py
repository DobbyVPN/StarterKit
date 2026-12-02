from types import SimpleNamespace
from typing import Any

from pydantic import SecretStr

from src.application.dto.payment_gateway import YooKassaGatewaySettingsDto
from src.core.enums import Currency, PaymentGatewayType
from src.infrastructure.dobby.config import DobbyConfig
from src.infrastructure.dobby.install_defaults import apply_payment_gateway_from_env


class Uow:
    def __init__(self) -> None:
        self.commits = 0

    async def __aenter__(self) -> "Uow":
        return self

    async def __aexit__(self, *args: Any) -> None: ...

    async def commit(self) -> None:
        self.commits += 1


class Gateways:
    def __init__(self) -> None:
        self.items = [
            SimpleNamespace(
                type=PaymentGatewayType.TELEGRAM_STARS,
                is_active=True,
                currency=Currency.XTR,
                settings=None,
            ),
            SimpleNamespace(
                type=PaymentGatewayType.YOOKASSA,
                is_active=False,
                currency=Currency.USD,
                settings=YooKassaGatewaySettingsDto(),
            ),
        ]

    async def get_by_type(self, gateway_type: PaymentGatewayType) -> Any:
        return next(g for g in self.items if g.type == gateway_type)

    async def get_active(self) -> list[Any]:
        return [g for g in self.items if g.is_active]

    async def update(self, gateway: Any) -> Any:
        return gateway


class Settings:
    def __init__(self) -> None:
        self.value = SimpleNamespace(default_currency=Currency.XTR)

    async def get(self) -> Any:
        return self.value

    async def update(self, settings: Any) -> Any:
        return settings


def config(shop: str = "123456", key: str = "test_abc") -> DobbyConfig:
    return DobbyConfig(yookassa_shop_id=shop, yookassa_secret_key=SecretStr(key))


async def test_installer_shop_turns_on_yookassa_in_rubles_only() -> None:
    gateways, settings, uow = Gateways(), Settings(), Uow()
    assert await apply_payment_gateway_from_env(config(), uow, gateways, settings)  # type: ignore[arg-type]
    yookassa = await gateways.get_by_type(PaymentGatewayType.YOOKASSA)
    assert yookassa.is_active and yookassa.currency == Currency.RUB
    assert yookassa.settings.shop_id == "123456"
    assert yookassa.settings.api_key.get_secret_value() == "test_abc"
    assert [g.type for g in await gateways.get_active()] == [PaymentGatewayType.YOOKASSA]
    assert settings.value.default_currency == Currency.RUB
    assert uow.commits == 1


async def test_shop_set_in_the_bot_is_not_overwritten() -> None:
    gateways, settings, uow = Gateways(), Settings(), Uow()
    yookassa = await gateways.get_by_type(PaymentGatewayType.YOOKASSA)
    yookassa.settings.shop_id = "999"
    assert not await apply_payment_gateway_from_env(config(), uow, gateways, settings)  # type: ignore[arg-type]
    assert yookassa.settings.shop_id == "999" and uow.commits == 0


async def test_nothing_happens_without_a_shop() -> None:
    gateways, settings, uow = Gateways(), Settings(), Uow()
    assert not await apply_payment_gateway_from_env(
        config(shop="", key=""), uow, gateways, settings
    )  # type: ignore[arg-type]
    assert uow.commits == 0
