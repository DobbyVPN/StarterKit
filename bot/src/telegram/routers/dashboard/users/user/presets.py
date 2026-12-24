"""Edit shared shortcuts in a draft, separate from the subscription grant handlers."""

from html import escape
from typing import Any

from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager, ShowMode, Window
from aiogram_dialog.api.internal import RawKeyboard
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.kbd import Button as BaseButton
from aiogram_dialog.widgets.kbd import Select as BaseSelect
from aiogram_dialog.widgets.text import Const, Format
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from magic_filter import F

from src.application.common import TranslatorRunner
from src.application.common.dao import SettingsDao
from src.application.common.policy import Permission, PermissionPolicy
from src.application.dto.durations import DEFAULT_BUTTONS, parse_button, validate_buttons
from src.application.use_cases.settings.commands.extra import (
    DurationButtonsChange,
    UpdateDurationButtons,
)
from src.core.branding import personalize
from src.core.constants import USER_KEY
from src.core.enums import BannerName
from src.core.utils.i18n_helpers import i18n_format_days
from src.telegram.states import DashboardUser
from src.telegram.widgets import Banner, IgnoreUpdate
from src.telegram.widgets.kbd import Button, Column, Row, Select, SwitchTo

DRAFT = "duration_draft"
ORIGINAL = "duration_original"
INDEX = "duration_index"


def can_edit(manager: DialogManager) -> bool:
    return PermissionPolicy.has_permission(
        manager.middleware_data[USER_KEY], Permission.SETTINGS_EXTRA
    )


def render_buttons(items: list[str], i18n: TranslatorRunner) -> list[dict[str, Any]]:
    result = []
    for index, item in enumerate(items):
        days, caption = parse_button(item)
        key, kwargs = i18n_format_days(abs(days))
        sign = "+" if days > 0 else "-"
        label = f"{sign}{i18n.get(key, **kwargs)} {caption}".rstrip()
        if days > 0 and caption.casefold() == "за отзыв":
            label = personalize("[[icon:gift|🎁]]") + label
        result.append({"index": index, "label": label, "days": days, "named": bool(caption)})
    return result


class DurationSelect(Select):
    """Pair short choices, giving named actions a whole row."""

    async def _render_keyboard(self, data: dict, manager: DialogManager) -> RawKeyboard:
        rows: RawKeyboard = []
        pending = False
        for row in await super()._render_keyboard(data, manager):
            for index, button in enumerate(row):
                if data["durations"][index]["named"] or len(button.text) > 10:
                    rows.append([button])
                    pending = False
                elif pending:
                    rows[-1].append(button)
                    pending = False
                else:
                    rows.append([button])
                    pending = True
        return rows


@inject
async def open_editor(
    callback: CallbackQuery,
    widget: BaseButton,
    dialog_manager: DialogManager,
    settings_dao: FromDishka[SettingsDao],
) -> None:
    if not can_edit(dialog_manager):
        return
    original = (await settings_dao.get()).extra.duration_buttons
    dialog_manager.dialog_data.update({ORIGINAL: list(original), DRAFT: list(original)})
    await dialog_manager.switch_to(DashboardUser.DURATION_BUTTONS)


@inject
async def draft_getter(
    dialog_manager: DialogManager, i18n: FromDishka[TranslatorRunner], **kwargs: Any
) -> dict[str, Any]:
    items = dialog_manager.dialog_data[DRAFT]
    return {"buttons": render_buttons(items, i18n)}


async def edit_getter(dialog_manager: DialogManager, **kwargs: Any) -> dict[str, Any]:
    data = dialog_manager.dialog_data
    index = data[INDEX]
    items = data[DRAFT]
    return {
        "current": escape(items[index]) if index < len(items) else "Новая кнопка",
        "existing": index < len(items),
        "up": 0 < index < len(items),
        "down": index < len(items) - 1,
    }


async def choose(
    callback: CallbackQuery, widget: BaseSelect, manager: DialogManager, index: int
) -> None:
    if 0 <= index < len(manager.dialog_data[DRAFT]):
        manager.dialog_data[INDEX] = index
        await manager.switch_to(DashboardUser.DURATION_EDIT)


async def add(callback: CallbackQuery, widget: BaseButton, manager: DialogManager) -> None:
    manager.dialog_data[INDEX] = len(manager.dialog_data[DRAFT])
    await manager.switch_to(DashboardUser.DURATION_EDIT)


async def change(message: Message, widget: MessageInput, manager: DialogManager) -> None:
    data = manager.dialog_data
    index = data[INDEX]
    items = list(data[DRAFT])
    items[index : index + 1] = [message.text or ""]
    manager.show_mode = ShowMode.EDIT
    try:
        data[DRAFT] = validate_buttons(items)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await manager.switch_to(DashboardUser.DURATION_BUTTONS)


async def modify(callback: CallbackQuery, widget: BaseButton, manager: DialogManager) -> None:
    data = manager.dialog_data
    items = data[DRAFT]
    index = data[INDEX]
    if not 0 <= index < len(items):
        return
    if widget.widget_id == "remove_duration":
        items.pop(index)
    else:
        dest = index + (-1 if widget.widget_id == "move_up" else 1)
        if 0 <= dest < len(items):
            items.insert(dest, items.pop(index))
    await manager.switch_to(DashboardUser.DURATION_BUTTONS)


async def reset(callback: CallbackQuery, widget: BaseButton, manager: DialogManager) -> None:
    manager.dialog_data[DRAFT] = list(DEFAULT_BUTTONS)


@inject
async def save(
    callback: CallbackQuery,
    widget: BaseButton,
    dialog_manager: DialogManager,
    update: FromDishka[UpdateDurationButtons],
) -> None:
    data = dialog_manager.dialog_data
    try:
        await update(
            dialog_manager.middleware_data[USER_KEY],
            DurationButtonsChange(data[ORIGINAL], data[DRAFT]),
        )
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await dialog_manager.switch_to(DashboardUser.EXPIRE_TIME)


settings_button = Button(
    Const(personalize("[[icon:settings|⚙️]] Настроить кнопки")),
    id="setup_duration",
    on_click=open_editor,
    when=F["can_edit"],
)

editor = Window(
    Banner(BannerName.DASHBOARD, "user", screen="profile"),
    Const(
        "<b>Настроить кнопки</b>\n\nВыберите кнопку для изменения. "
        "После сохранения список обновится во всех карточках. "
        "Срок подписки останется прежним."
    ),
    Column(
        Select(
            Format("{item[label]}"),
            id="choose_duration",
            item_id_getter=lambda item: item["index"],
            items="buttons",
            type_factory=int,
            on_click=choose,
        )
    ),
    Button(Const("Добавить кнопку"), id="add_duration", on_click=add),
    Button(Const("Восстановить стандартные"), id="reset_duration", on_click=reset),
    Row(
        Button(Const("Сохранить"), id="save_duration", on_click=save),
        SwitchTo(Const("Отмена"), id="cancel_duration", state=DashboardUser.EXPIRE_TIME),
    ),
    IgnoreUpdate(),
    state=DashboardUser.DURATION_BUTTONS,
    getter=draft_getter,
)

edit = Window(
    Banner(BannerName.DASHBOARD, "user", screen="profile"),
    Format(
        "<b>{current}</b>\n\nВведите количество дней и при желании "
        "подпись до 32 символов. Например, <code>+9 за отзыв</code> или <code>-3</code>."
    ),
    Row(
        Button(Const("Выше"), id="move_up", on_click=modify, when=F["up"]),
        Button(Const("Ниже"), id="move_down", on_click=modify, when=F["down"]),
    ),
    Button(Const("Удалить кнопку"), id="remove_duration", on_click=modify, when=F["existing"]),
    SwitchTo(Const("Назад"), id="back_duration", state=DashboardUser.DURATION_BUTTONS),
    MessageInput(change),
    IgnoreUpdate(),
    state=DashboardUser.DURATION_EDIT,
    getter=edit_getter,
)
