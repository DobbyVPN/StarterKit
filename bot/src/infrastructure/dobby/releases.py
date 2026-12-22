"""Read only stable public releases from the two official repositories."""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from typing import Any

import httpx
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from loguru import logger

KIT = "DobbyVPN/StarterKit"
APP = "DobbyVPN/DobbyVPN"
IOS = "https://apps.apple.com/us/app/dobbyvpn-do-better-by-vpn/id6741442515"
TAG = re.compile(r"v(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")


@dataclass(frozen=True)
class Release:
    repo: str
    tag: str
    published: datetime
    notes: str
    assets: frozenset[str]

    @property
    def version(self) -> list[int]:
        return [int(n) for n in self.tag[1:].split(".")]

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo}/releases/tag/{self.tag}"


def summary(body: str) -> str:
    lines = []
    for line in body.splitlines():
        line = line.strip()
        if line.startswith(("#", "<", "```")):
            continue
        line = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", line).strip(" -*`•")
        if not line or re.search(r"https?://|www\.|@|[a-zа-я]\.[a-zа-я]{2,}", line, re.I):
            continue
        lines.append(line)
        if len(lines) == 3:
            break
    return "\n".join(f"• {s}" for s in lines)[:360].strip()


def parse_release(repo: str, data: dict[str, Any]) -> Release | None:
    tag = data.get("tag_name")
    if (
        data.get("draft") is not False
        or data.get("prerelease") is not False
        or not isinstance(tag, str)
        or not TAG.fullmatch(tag)
        or data.get("html_url") != f"https://github.com/{repo}/releases/tag/{tag}"
    ):
        return None
    try:
        published = datetime.fromisoformat(str(data.get("published_at")))
    except ValueError:
        return None
    if not published.tzinfo or published > datetime.now(timezone.utc):
        return None
    prefix = f"https://github.com/{repo}/releases/download/{tag}/"
    assets = frozenset(
        item["name"]
        for item in (data["assets"] if isinstance(data.get("assets"), list) else [])
        if isinstance(item, dict)
        and isinstance(item.get("name"), str)
        and item.get("browser_download_url") == prefix + item["name"]
        and item.get("state") == "uploaded"
    )
    body = data.get("body")
    return Release(repo, tag, published, summary(body if isinstance(body, str) else ""), assets)


async def latest(repo: str) -> Release | None:
    if repo not in (APP, KIT):
        return None
    try:
        return await fetch_release(repo)
    except (httpx.HTTPError, ValueError):
        logger.warning("Cannot check {} releases, deferring until next run", repo)
        return None


async def fetch_release(repo: str) -> Release | None:
    async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
        response = await client.get(f"https://api.github.com/repos/{repo}/releases/latest")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        data = response.json()
        release = parse_release(repo, data) if isinstance(data, dict) else None
        if release and repo == APP and not installers(release):
            return None
        return release


def installers(release: Release) -> dict[str, str]:
    files = {
        "Android": f"DobbyVPN-{release.tag}-sign.apk",
        "Windows": "dobbyVPN-windows-amd64.msi",
        "macOS · Apple Silicon": "dobbyVPN-macos-aarch64.pkg",
        "macOS · Intel": "dobbyVPN-macos-amd64.pkg",
        "Linux": "dobbyVPN-linux.deb",
    }
    return {name: filename for name, filename in files.items() if filename in release.assets}


def app_notice(release: Release) -> tuple[str, InlineKeyboardMarkup]:
    prefix = f"https://github.com/{APP}/releases/download/{release.tag}/"
    buttons = [
        InlineKeyboardButton(text=platform, url=prefix + filename)
        for platform, filename in installers(release).items()
    ]
    buttons.append(InlineKeyboardButton(text="iOS · App Store", url=IOS))
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton(text="Обновить · все файлы релиза", url=release.url)])
    rows.append(
        [InlineKeyboardButton(text="Отключить уведомления", callback_data="app_releases:off")]
    )
    body = f"<b>Вышла новая версия DobbyVPN {release.tag}</b>"
    if release.notes:
        body += "\n\n" + escape(release.notes)
    body += "\n\nВыберите устройство для обновления. В App Store версия может появиться позже."
    return body, InlineKeyboardMarkup(inline_keyboard=rows)
