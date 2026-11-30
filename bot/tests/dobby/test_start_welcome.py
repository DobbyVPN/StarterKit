# ruff: noqa: E501  (the welcome text is compared line for line)
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from adaptix import Retort

from src.core.config import AppConfig
from src.core.enums import Locale
from src.infrastructure.di.providers.i18n import I18nProvider
from src.telegram.routers.menu.handlers import _send_welcome

WELCOME = """Привет! Это DobbyVPN 👋

Блокируют не страны, а способы подключения — поэтому мы делаем ставку на них.

• Много протоколов в одной подписке. Если один перестаёт работать, приложение само выбирает другой — ничего переключать не нужно
• Мы постоянно дорабатываем протоколы под новые блокировки
• Одна ссылка, одно приложение — нажали Connect, и всё

Выберите тариф ниже 👇"""


@pytest.fixture(scope="module")
def i18n() -> Any:
    hub = I18nProvider().get_translator_hub(AppConfig.get(), Retort())
    return hub.get_translator_by_locale(Locale.RU)


class Subscriptions:
    def __init__(self, current: Optional[object]) -> None:
        self.current = current

    async def get_current(self, user_id: int) -> Optional[object]:
        return self.current


async def _sent(i18n: Any, current: Optional[object]) -> list[str]:
    sent: list[str] = []

    async def send(text: str) -> None:
        sent.append(text)

    user = SimpleNamespace(id=1)
    await _send_welcome(user, send, Subscriptions(current), i18n)  # type: ignore[arg-type]
    return sent


async def test_new_user_gets_the_welcome_text_exactly(i18n: Any) -> None:
    assert await _sent(i18n, None) == [WELCOME]


@pytest.mark.parametrize("status", ["ACTIVE", "EXPIRED", "DISABLED"])
async def test_user_with_a_subscription_gets_only_the_usual_screen(i18n: Any, status: str) -> None:
    assert await _sent(i18n, SimpleNamespace(status=status)) == []
