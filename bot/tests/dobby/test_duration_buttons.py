from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.application.dto import ExtraSettingsDto, SettingsDto, UserDto
from src.application.dto.durations import DEFAULT_BUTTONS, validate_buttons
from src.application.use_cases.settings.commands.extra import (
    DurationButtonsChange,
    UpdateDurationButtons,
)
from src.core import branding
from src.core.constants import USER_KEY
from src.core.enums import Role
from src.core.exceptions import PermissionDeniedError
from src.infrastructure.di.providers.retort import RetortProvider
from src.telegram.routers.dashboard.users.user import dialog, presets
from src.telegram.states import DashboardUser


def test_old_settings_and_roundtrip():
    retort = RetortProvider().get_retort()
    extra = retort.load({"mini_app_reserve": True}, ExtraSettingsDto)
    assert extra.duration_buttons == list(DEFAULT_BUTTONS)
    extra.duration_buttons = ["+9 за отзыв", "-3"]
    saved = retort.load(retort.dump(extra), ExtraSettingsDto)
    assert saved.duration_buttons == extra.duration_buttons
    assert saved.mini_app_reserve
    extra.duration_buttons = []
    assert retort.load(retort.dump(extra), ExtraSettingsDto).duration_buttons == []


@pytest.mark.parametrize(
    "items",
    [
        ["0"],
        ["9", " +9 "],
        ["9 <b>"],
        ["9 a\nb"],
        ["9 " + "x" * 33],
        ["10000"],
        ["x"],
        [str(i + 1) for i in range(25)],
    ],
)
def test_bad_input(items):
    with pytest.raises(ValueError):
        validate_buttons(items)


@pytest.mark.asyncio
async def test_render(monkeypatch):
    monkeypatch.setitem(branding.ICONS, "gift", "123456")
    translator = Mock()
    translator.get.side_effect = lambda key, value: f"{value} дней"
    data = {"durations": presets.render_buttons(list(DEFAULT_BUTTONS), translator)}
    rows = await dialog.expire_time.find("duration_select").render_keyboard(data, Mock())
    assert [len(row) for row in rows] == [2, 2, 2, 2, 2, 1]
    assert rows[-1][0].text.strip() == "+9 дней за отзыв"
    assert rows[-1][0].icon_custom_emoji_id == "123456"
    assert rows[-1][0].callback_data == "duration_select:9"
    assert rows[0][1].callback_data == "duration_select:-1"


@pytest.mark.asyncio
async def test_draft():
    owner = UserDto(role=Role.OWNER, name="owner")
    manager = SimpleNamespace(
        dialog_data={}, middleware_data={USER_KEY: owner}, switch_to=AsyncMock()
    )
    settings = SettingsDto()
    settings.extra.duration_buttons = ["+1"]
    dao = AsyncMock()
    dao.get.return_value = settings
    await presets.open_editor.__dishka_orig_func__(None, None, manager, dao)
    await presets.add(None, None, manager)
    message = AsyncMock(text="9 за отзыв")
    await presets.change(message, None, manager)
    assert manager.dialog_data[presets.DRAFT] == ["+1", "+9 за отзыв"]
    await presets.modify(None, Mock(widget_id="move_up"), manager)
    assert manager.dialog_data[presets.DRAFT] == ["+9 за отзыв", "+1"]
    await presets.choose(None, None, manager, 0)
    message.text = "-3"
    await presets.change(message, None, manager)
    assert manager.dialog_data[presets.DRAFT] == ["-3", "+1"]
    await presets.modify(None, Mock(widget_id="remove_duration"), manager)
    assert manager.dialog_data[presets.DRAFT] == ["+1"]
    await presets.reset(None, None, manager)
    assert manager.dialog_data[presets.DRAFT] == list(DEFAULT_BUTTONS)
    assert settings.extra.duration_buttons == ["+1"]
    dao.update.assert_not_awaited()
    action = AsyncMock()
    await presets.save.__dishka_orig_func__(None, None, manager, action)
    action.assert_awaited_once_with(owner, DurationButtonsChange(["+1"], list(DEFAULT_BUTTONS)))
    manager.switch_to.assert_awaited_with(DashboardUser.EXPIRE_TIME)


@pytest.mark.asyncio
async def test_save_policy_and_stale_draft():
    settings = SettingsDto()
    dao, uow = AsyncMock(), AsyncMock()
    dao.get.return_value = settings
    save = UpdateDurationButtons(uow, dao)
    change = DurationButtonsChange(list(DEFAULT_BUTTONS), ["9 за отзыв", "-3"])
    with pytest.raises(PermissionDeniedError):
        await save(UserDto(role=Role.ADMIN, name="admin"), change)
    dao.update.assert_not_awaited()
    owner = UserDto(role=Role.OWNER, name="owner")
    await save(owner, change)
    assert settings.changed_data == {"extra": {"duration_buttons": ["+9 за отзыв", "-3"]}}
    with pytest.raises(ValueError):
        await save(owner, change)
    uow.commit.assert_awaited_once()
