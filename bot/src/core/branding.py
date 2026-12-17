"""Operator-owned presentation, loaded once at startup. No credentials in theme files."""

import os
import re
from pathlib import Path

ROOT = Path(os.getenv("BOT_THEME_DIR") or "assets/brand")


def cards_enabled() -> bool:
    return os.getenv("BOT_THEME", "cards").strip().lower() == "cards"


def palette() -> tuple[str, str]:
    return {
        "forest": ("#193e35", "#9cebc2"),
        "graphite": ("#1c2024", "#83d6be"),
    }.get(os.getenv("BOT_PALETTE", "graphite"), ("#153b59", "#82e6ee"))


def label(key: str, fallback: str) -> str:
    value = os.getenv(key, "").strip()
    return value if re.fullmatch(r"[\w .+()-]{1,36}", value) else fallback


def personalize(text: str) -> str:
    return text.replace("[[service]]", label("BOT_BRAND_NAME", "VPN")).replace(
        "[[app]]", label("BOT_APP_NAME", "DobbyVPN")
    )
