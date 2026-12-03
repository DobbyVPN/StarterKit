from pathlib import Path
from typing import Literal

from pydantic import SecretStr, model_validator

from src.core.config.base import BaseConfig

# Renewal reminders, hours before expiry; one more is sent at expiry. The single place for the
# defaults (3 days and 1 day). Owners override with DOBBY_REMINDER_HOURS_BEFORE, e.g. [72, 24].
DEFAULT_REMINDER_HOURS_BEFORE: tuple[int, ...] = (72, 24)


class DobbyConfig(BaseConfig, env_prefix="DOBBY_"):
    # Where the key list goes when no SFTP server is set: a local file (development).
    export_path: Path = Path("/opt/remnashop/data/users.json")

    # The VPN server's SFTP-only account for the key list. Empty host: write export_path.
    # The user name comes from the team that runs the server: there is no default.
    sftp_host: str = ""
    sftp_port: int = 22
    sftp_user: str = ""
    sftp_key_path: Path = Path("/opt/remnashop/data/sftp_key")
    # The server's host key, e.g. "ssh-ed25519 AAAA...": pinned, never trusted on first use.
    sftp_host_key: str = ""
    # The seller's ingress, when the VPN server is reachable only through it (ssh jump).
    # Empty: connect to sftp_host directly. sftp_host is then the VPN server's tunnel address.
    sftp_jump_host: str = ""
    sftp_jump_port: int = 22
    sftp_jump_user: str = ""
    sftp_jump_host_key: str = ""

    # Subscription link shown to the user. "{id}" is replaced with the user's key, e.g.
    # https://<subscription host>/keys/{id}/dobby.toml. The ".invalid" default means no server.
    subscription_url_template: str = "https://sub.example.invalid/{id}"

    # YooKassa shop from the installer: applied once, while the gateway has no shop yet.
    yookassa_shop_id: str = ""
    yookassa_secret_key: SecretStr = SecretStr("")

    # A full export is forced at least this often even if nothing changed.
    force_export_interval_seconds: int = 3600

    # How the bot receives Telegram updates. "polling" (default) needs no domain and no inbound
    # connections. "webhook" needs APP_DOMAIN with HTTPS in front of the bot.
    telegram_mode: Literal["polling", "webhook"] = "polling"

    reminder_hours_before: list[int] = list(DEFAULT_REMINDER_HOURS_BEFORE)

    # "Connect DobbyVPN" screen: where to download the app.
    # Direct file links: release files with a fixed name are taken from the latest release.
    download_url_ios: str = "https://apps.apple.com/us/app/dobbyvpn-do-better-by-vpn/id6741442515"
    download_url_windows: str = (
        "https://github.com/DobbyVPN/DobbyVPN/releases/latest/download/dobbyVPN-windows-amd64.msi"
    )
    download_url_macos: str = (
        "https://github.com/DobbyVPN/DobbyVPN/releases/latest/download/dobbyVPN-macos-aarch64.pkg"
    )
    download_url_macos_intel: str = (
        "https://github.com/DobbyVPN/DobbyVPN/releases/latest/download/dobbyVPN-macos-amd64.pkg"
    )
    # The Android file name carries the version, so by default the bot looks the current
    # file up in the latest release of this repository. Set a URL to use it instead.
    download_url_android: str = ""
    releases_repository: str = "DobbyVPN/DobbyVPN"

    # The owner's time zone: where "today" and "this month" start in the admin summary.
    timezone: str = "Europe/Moscow"
    # Choosing and paying in one message widget (Bot API 10.4). Off: the usual screens only.
    purchase_widget: bool = True

    # Optional video or page showing how to connect; adds a button to "Connect DobbyVPN".
    connect_guide_url: str = ""

    # Referral bonus for the invited friend on their first payment, in days (0 = none).
    # The inviter's reward is set in the admin menu (referral system).
    referral_friend_bonus_days: int = 30

    @model_validator(mode="after")
    def require_sftp_users(self) -> "DobbyConfig":
        # Checked when the config loads, so the bot and the worker stop at start, not on the
        # first upload.
        if self.sftp_host and not self.sftp_user:
            raise ValueError("DOBBY_SFTP_USER is required with DOBBY_SFTP_HOST")
        if self.sftp_jump_host and not self.sftp_jump_user:
            raise ValueError("DOBBY_SFTP_JUMP_USER is required with DOBBY_SFTP_JUMP_HOST")
        return self
