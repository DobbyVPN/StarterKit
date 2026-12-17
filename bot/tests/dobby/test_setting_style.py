from unittest.mock import Mock

import pytest
from aiogram.enums import ButtonStyle
from aiogram_dialog.widgets.text import Const
from magic_filter import F

from src.telegram.widgets.kbd import Button, Select
from src.telegram.widgets.setting_style import enabled_style


@pytest.mark.asyncio
async def test_mixed_list_uses_item_state():
    widget = Select(
        Const("Toggle"),
        id="choice",
        item_id_getter=str,
        items=[1, 0],
        style=enabled_style(F["item"]),
    )
    rows = await widget.render_keyboard({"enabled": False}, Mock())
    assert [btn.style for row in rows for btn in row] == [ButtonStyle.SUCCESS, None]


@pytest.mark.asyncio
async def test_setting_keeps_adaptive_icon_and_action():
    widget = Button(
        Const('<tg-emoji emoji-id="123">✅</tg-emoji> Toggle'),
        id="setting",
        style=enabled_style(F["enabled"]),
    )
    for enabled in (False, True, False):
        button = (await widget.render_keyboard({"enabled": enabled}, Mock()))[0][0]
        assert button.style == (ButtonStyle.SUCCESS if enabled else None)
        assert button.icon_custom_emoji_id == "123"
        assert button.callback_data == "setting"
