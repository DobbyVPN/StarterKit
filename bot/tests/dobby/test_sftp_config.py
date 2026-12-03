import pytest
from pydantic import ValidationError

from src.infrastructure.dobby.config import DobbyConfig

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample"


def test_sftp_host_without_user_fails_at_load() -> None:
    with pytest.raises(ValidationError, match="DOBBY_SFTP_USER is required"):
        DobbyConfig(sftp_host="10.0.0.2", sftp_host_key=KEY)


def test_user_has_no_default() -> None:
    assert DobbyConfig().sftp_user == ""


def test_user_given_with_host_loads() -> None:
    config = DobbyConfig(sftp_host="10.0.0.2", sftp_user="botuser", sftp_host_key=KEY)
    assert config.sftp_user == "botuser"
