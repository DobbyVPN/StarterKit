"""Settings shared by Telegram and the standalone scheduler."""

from enum import StrEnum, auto
from pathlib import Path
from typing import Final, Optional

from pydantic import RedisDsn, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR: Final[Path] = Path(__file__).resolve().parents[2]
LOG_DIR: Final[Path] = BASE_DIR / "logs"


class UpperStrEnum(StrEnum):
    @staticmethod
    def _generate_next_value_(name: str, start: int, count: int, last_values: list) -> str:
        return name


class LogLevel(UpperStrEnum):
    CRITICAL = auto()
    FATAL = auto()
    ERROR = auto()
    WARN = auto()
    WARNING = auto()
    INFO = auto()
    DEBUG = auto()
    NOTSET = auto()


class BaseConfig(BaseSettings):
    model_config = SettingsConfigDict(
        extra="ignore",
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
    )


class LogConfig(BaseConfig, env_prefix="LOG_"):
    to_file: bool = True
    level: LogLevel = LogLevel.INFO
    rotation: str = "100MB"  # "00:00"
    compression: str = "zip"
    retention: str = "3 days"


class RedisConfig(BaseConfig, env_prefix="REDIS_"):
    host: str = "remnashop-redis"
    port: int = 6379
    name: str = "0"
    password: Optional[SecretStr] = None

    @property
    def dsn(self) -> str:
        return RedisDsn.build(
            scheme="redis",
            password=self.password.get_secret_value() if self.password else None,
            host=self.host,
            port=self.port,
            path=self.name,
        ).unicode_string()
