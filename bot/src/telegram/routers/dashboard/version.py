import re

from aiogram_dialog import DialogManager
from aiogram_dialog.widgets.text import Text

from src.__version__ import __version__
from src.core.config import AppConfig
from src.core.constants import CONFIG_KEY


class AdminVersion(Text):
    """Keep the build suffix out of release comparisons and customer messages."""

    async def _render_text(self, data: dict, manager: DialogManager) -> str:
        config: AppConfig = manager.middleware_data[CONFIG_KEY]
        commit = config.build.commit
        if commit and re.fullmatch(r"[0-9a-fA-F]{7,40}", commit):
            return f"{__version__}+{commit[:7].lower()}"
        return __version__
