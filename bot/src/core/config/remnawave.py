from httpx import Cookies
from pydantic import SecretStr, field_validator

from src.core.utils.validators import is_valid_domain

from .base import BaseConfig


class RemnawaveConfig(BaseConfig, env_prefix="REMNAWAVE_"):
    host: SecretStr = SecretStr("http://remnawave:3000")
    # The Dobby backend replaced the panel: nothing calls it, so these are no longer required.
    token: SecretStr = SecretStr("")
    caddy_token: SecretStr = SecretStr("")
    cf_client_id: SecretStr = SecretStr("")
    cf_client_secret: SecretStr = SecretStr("")
    webhook_secret: SecretStr = SecretStr("")
    cookie: SecretStr = SecretStr("")

    @property
    def is_external(self) -> bool:
        return self.url.get_secret_value().startswith("https://")

    @property
    def url(self) -> SecretStr:
        clean_host = self.host.get_secret_value().strip().rstrip("/")

        if "://" in clean_host:
            final_url = clean_host
        elif is_valid_domain(clean_host):
            final_url = f"https://{clean_host}"
        else:
            final_url = f"http://{clean_host}"

        host_part = final_url.split("://")[-1]
        if ":" not in host_part and final_url.startswith("http://"):
            final_url = f"{final_url}:3000"

        return SecretStr(final_url)

    @property
    def cookies(self) -> Cookies:
        raw_cookie = self.cookie.get_secret_value()
        cookies = Cookies()

        if raw_cookie and "=" in raw_cookie:
            key, value = raw_cookie.split("=", 1)
            cookies.set(key.strip(), value.strip())

        return cookies

    @field_validator("cookie")
    @classmethod
    def validate_cookie(cls, field: SecretStr) -> SecretStr:
        cookie = field.get_secret_value()

        if not cookie:
            return field

        cookie = cookie.strip()

        if "=" not in cookie or cookie.startswith("=") or cookie.endswith("="):
            raise ValueError("REMNAWAVE_COOKIE must be in 'key=value' format")

        return field
