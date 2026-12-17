"""Show the current boolean value, independent of the icon pack or language."""

from aiogram.enums import ButtonStyle
from aiogram_dialog.widgets.style import Style
from magic_filter import MagicFilter


def enabled_style(condition: MagicFilter) -> Style:
    return Style(ButtonStyle.SUCCESS, when=condition)
