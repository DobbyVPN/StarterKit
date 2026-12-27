from pathlib import Path
from typing import Self

from pydantic import PostgresDsn, SecretStr, field_validator, model_validator
from pydantic_core.core_schema import FieldValidationInfo

from .base import BaseConfig
from .validators import validate_not_change_me


class DatabaseConfig(BaseConfig, env_prefix="DATABASE_"):
    host: str = "remnashop-db"
    port: int = 5432
    name: str = "remnashop"
    user: str = "remnashop"
    password: SecretStr | None = None
    sqlite_path: Path | None = None

    @model_validator(mode="after")
    def require_database(self) -> Self:
        if self.sqlite_path is None and self.password is None:
            raise ValueError("DATABASE_PASSWORD is required for PostgreSQL")
        if self.sqlite_path is not None and not self.sqlite_path.is_absolute():
            raise ValueError("DATABASE_SQLITE_PATH must be absolute")
        return self

    echo: bool = False
    echo_pool: bool = False
    pool_size: int = 10
    max_overflow: int = 20
    pool_timeout: int = 30
    pool_recycle: int = 1800

    @property
    def dsn(self) -> str:
        if self.sqlite_path is not None:
            raise ValueError("Use the configured SQLite engine, not PostgreSQL migrations")
        assert self.password is not None
        return PostgresDsn.build(
            scheme="postgresql+asyncpg",
            username=self.user,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            path=self.name,
        ).unicode_string()

    @field_validator("password")
    @classmethod
    def validate_database_password(cls, field: SecretStr, info: FieldValidationInfo) -> SecretStr:
        validate_not_change_me(field, info)
        return field
