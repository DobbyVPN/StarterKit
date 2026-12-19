"""Operator-owned presentation, loaded once at startup. No credentials in theme files."""

import json
import os
import re
from pathlib import Path

ROOT = Path(os.getenv("BOT_THEME_DIR") or "assets/brand")


def cards_enabled() -> bool:
    return os.getenv("BOT_THEME", "cards").strip().lower() == "cards"


def checkout_banner(name: str, language: str, enabled: bool) -> Path | None:
    if not enabled or not cards_enabled():
        return None
    path = ROOT / "banners" / language / f"{name}.png"
    return path if path.is_file() else None


def palette() -> tuple[str, str]:
    return {
        "forest": ("#193e35", "#9cebc2"),
        "graphite": ("#1c2024", "#83d6be"),
    }.get(os.getenv("BOT_PALETTE", "graphite"), ("#153b59", "#82e6ee"))


def label(key: str, fallback: str) -> str:
    value = os.getenv(key, "").strip()
    return value if re.fullmatch(r"[\w .+()-]{1,36}", value) else fallback


def personalize(text: str) -> str:
    text = re.sub(r"\[\[icon:([a-z0-9_-]+)\|([^<>\[\]{}\s]{1,12})\]\]", message_icon, text)
    return text.replace("[[service]]", label("BOT_BRAND_NAME", "VPN")).replace(
        "[[app]]", label("BOT_APP_NAME", "DobbyVPN")
    )


def load_map(path: Path) -> dict[str, str]:
    try:
        values = json.loads(path.read_text("utf8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(values, dict):
        return {}
    return {k: v for k, v in values.items() if isinstance(v, str)}


BUTTON_COPY = load_map(ROOT / "button-copy.json")
SYMBOLS = load_map(ROOT / "symbols.json")
BUTTONS = load_map(ROOT / "buttons.json")
ICONS = {
    k: v for k, v in load_map(ROOT / "icons.json").items() if re.fullmatch(r"[1-9][0-9]{0,19}", v)
}


def message_icon(match: re.Match[str]) -> str:
    name, fallback = match.groups()
    if name not in ICONS:
        return fallback
    return f'<tg-emoji emoji-id="{ICONS[name]}">{fallback}</tg-emoji>'


def style_template(source: str) -> str:
    """Style static labels before Fluent inserts user text, links and other data."""
    if not SYMBOLS:
        return source

    source = re.sub(r"([0-9])\ufe0f\u20e3", r"\1.", source)

    def replace(match: re.Match[str]) -> str:
        glyph = match.group()
        role = SYMBOLS.get(glyph.rstrip("\ufe0f"), "")
        if not role:
            return glyph
        if "status_" + role in ICONS:
            role = "status_" + role
        return f"[[icon:{role}|{glyph}]]"

    return re.sub(
        r"\[\[icon:[^\]]+\]\]|<tg-emoji[^>]*>.*?</tg-emoji>|<[^>]+>|[^\x00-\x7f](?:\u200d[^\x00-\x7f])*\ufe0f?",
        replace,
        source,
    )


def button_icon(key: str, text: str) -> tuple[str, str | None]:
    parts = text.split(maxsplit=1)
    prefix = parts[0].rstrip("\ufe0f") if parts else ""
    role = BUTTONS.get(key)
    if not role and key.startswith("btn-"):
        role = SYMBOLS.get(prefix)
    icon = ICONS.get(role or "")
    if not icon:
        return text, None
    if prefix in SYMBOLS and len(parts) == 2:
        clean = parts[1]
    else:
        clean = re.sub(r"^[\U0001F000-\U0001FAFF\u2190-\u2bff\ufe0f\u200d]+\s+", "", text, count=1)
    return (clean, icon) if clean.strip() else (text, None)
