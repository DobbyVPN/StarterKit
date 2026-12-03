import pytest
from pydantic import ValidationError

from src.infrastructure.dobby.config import DobbyConfig

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample"


def test_sftp_host_without_user_fails_at_load() -> None:
    with pytest.raises(ValidationError, match="DOBBY_SFTP_USER is required"):
        DobbyConfig(sftp_host="10.0.0.2", sftp_host_key=KEY)


def test_jump_host_without_user_fails_at_load() -> None:
    with pytest.raises(ValidationError, match="DOBBY_SFTP_JUMP_USER is required"):
        DobbyConfig(
            sftp_host="10.0.0.2",
            sftp_user="botuser",
            sftp_host_key=KEY,
            sftp_jump_host="203.0.113.5",
            sftp_jump_host_key=KEY,
        )


def test_users_have_no_default() -> None:
    config = DobbyConfig()
    assert config.sftp_user == ""
    assert config.sftp_jump_user == ""


def test_names_given_with_hosts_load() -> None:
    config = DobbyConfig(
        sftp_host="10.0.0.2",
        sftp_user="botuser",
        sftp_host_key=KEY,
        sftp_jump_host="203.0.113.5",
        sftp_jump_user="jumpuser",
        sftp_jump_host_key=KEY,
    )
    assert (config.sftp_user, config.sftp_jump_user) == ("botuser", "jumpuser")
