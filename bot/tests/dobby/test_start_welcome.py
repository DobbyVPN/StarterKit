from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiogram_dialog import ShowMode, StartMode

from src.telegram.routers.menu.handlers import (
    on_channel_confirm,
    on_rules_accept,
    on_start_command,
)
from src.telegram.states import MainMenu


@pytest.mark.parametrize("handler", [on_start_command, on_rules_accept, on_channel_confirm])
async def test_entry_opens_menu_without_separate_welcome(handler: Any) -> None:
    message = SimpleNamespace(answer=AsyncMock())
    event = message if handler is on_start_command else SimpleNamespace(message=message)
    manager = SimpleNamespace(start=AsyncMock())
    await handler(event, SimpleNamespace(log="test"), manager)
    message.answer.assert_not_awaited()
    manager.start.assert_awaited_once_with(
        state=MainMenu.MAIN, mode=StartMode.RESET_STACK, show_mode=ShowMode.DELETE_AND_SEND
    )
