import functools
import hashlib
from pathlib import Path
from typing import Any, Optional

from aiogram.types import ContentType
from aiogram_dialog import DialogManager
from aiogram_dialog.api.entities import MediaAttachment
from aiogram_dialog.widgets.common import Whenable
from aiogram_dialog.widgets.media import StaticMedia
from loguru import logger

from src.application.dto import TelegramUserDto
from src.core.branding import ROOT, cards_enabled
from src.core.config import AppConfig
from src.core.constants import CONFIG_KEY, USER_KEY
from src.core.enums import BannerFormat, BannerName, Locale
from src.telegram.cards import CardMedia, card_for, photo

# Older images copied this logo into persistent user volumes on first boot.
# Leave those files untouched and keep operator replacements working.
_LEGACY_LOGO = "3e075b1c6de4c5b2d95c2077dbd4d7a52526bff9d1a95ed465f36e1aefb7761a"


@functools.lru_cache(maxsize=128)
def usable_image(path: Path) -> bool:
    if not path.is_file():
        return False
    if path.suffix == ".png":
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() != _LEGACY_LOGO
    return True


@functools.lru_cache(maxsize=64)
def get_banner(
    banners_dir: Path,
    default_banners_dir: Path,
    name: BannerName,
    locale: Locale,
    default_locale: Locale,
) -> tuple[Path, ContentType] | None:
    search_targets = [
        (banners_dir / locale, name),
        (banners_dir / locale, BannerName.DEFAULT),
        (banners_dir / default_locale, name),
        (banners_dir / default_locale, BannerName.DEFAULT),
        (banners_dir, BannerName.DEFAULT),
        (default_banners_dir / locale, name),
        (default_banners_dir / locale, BannerName.DEFAULT),
        (default_banners_dir / default_locale, name),
        (default_banners_dir / default_locale, BannerName.DEFAULT),
        (default_banners_dir, BannerName.DEFAULT),
    ]

    for directory, banner_name in search_targets:
        if not directory.exists():
            continue

        for banner_format in BannerFormat:
            candidate = directory / f"{banner_name}.{banner_format}"
            if usable_image(candidate):
                logger.debug(f"Banner '{banner_name}' found at '{candidate}'")
                return candidate, banner_format.content_type

    return None


def screen_banner(screen: str, data: dict[str, Any]) -> str:
    if screen == "home":
        if data.get("admin_view"):
            return "admin"
        return {"ACTIVE": "subscription", "EXPIRED": "renew", "PAUSED": "support"}.get(
            str(data.get("sub_state")), "welcome"
        )
    if screen in ("success", "trial"):
        if data.get("purchase_type") == "RENEW":
            return "renew"
        return "ready" if data.get("key_issued") else "key-issuing"
    if screen == "purchase":
        return "renew" if data.get("purchase_type") == "RENEW" else "subscription"
    return screen


class Banner(StaticMedia):
    def __init__(self, name: BannerName, section: str, *, screen: str = "") -> None:
        self.section = section
        self.screen = screen or section
        self.banner_name = name
        super().__init__(path="path", url=None, type=ContentType.UNKNOWN, when=self._is_use_banners)

    def _is_use_banners(
        self,
        data: dict[str, Any],
        widget: Whenable,
        dialog_manager: DialogManager,
    ) -> bool:
        config: AppConfig = dialog_manager.middleware_data[CONFIG_KEY]
        return config.bot.use_banners and cards_enabled()

    async def _render_media(self, data: dict, manager: DialogManager) -> Optional[MediaAttachment]:
        user: TelegramUserDto = manager.middleware_data[USER_KEY]
        config: AppConfig = manager.middleware_data[CONFIG_KEY]

        if self.screen:
            selected = screen_banner(self.screen, data)
            path = ROOT / "banners" / user.language / f"{selected}.png"
            if selected == "key-issuing" and not usable_image(path):
                path = path.with_name("subscription.png")
            if usable_image(path):
                return MediaAttachment(
                    type=ContentType.PHOTO, path=path, use_pipe=self.use_pipe, **self.media_params
                )

        section = self.section
        if section == "home":
            section = "admin" if data.get("admin_view") else str(data.get("sub_state", "")).lower()
        image = ROOT / "banners" / f"{section}.png"
        if usable_image(image):
            return MediaAttachment(
                type=ContentType.PHOTO, path=image, use_pipe=self.use_pipe, **self.media_params
            )

        # Keep legacy operator overrides on screens that previously loaded static banners.
        if self.banner_name in (BannerName.DASHBOARD, BannerName.REFERRAL) or section in (
            "payments",
            "catalog",
            "my_vpn",
            "gift_self",
        ):
            custom = get_banner(
                banners_dir=config.banners_dir,
                default_banners_dir=config.default_banners_dir,
                name=self.banner_name,
                locale=user.language,
                default_locale=config.default_locale,
            )
            if custom:
                path, kind = custom
                return MediaAttachment(
                    type=kind, path=path, use_pipe=self.use_pipe, **self.media_params
                )

        content = await photo(card_for(section, data))
        return CardMedia(content) if content else None
