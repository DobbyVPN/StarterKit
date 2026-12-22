from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.types import Message

from src.core.public_docs import install
from src.infrastructure.services.command import CommandService
from src.telegram import service_info
from src.telegram.purchase_widget.router import on_privacy, on_terms


def test_validate_pair_before_replacement(tmp_path: Path) -> None:
    target = tmp_path / "theme"
    terms = tmp_path / "terms.html"
    policy = tmp_path / "privacy.html"
    terms.write_text("<b>Условия</b>")
    policy.write_text("Privacy")
    install(tmp_path, target)
    terms.write_text("replacement")
    for bad in ("", " ", "{{date}}", "<b>X", "😀" * 2049, "<a href='file:/x'>X</a>"):
        policy.write_text(bad)
        with pytest.raises(ValueError):
            install(tmp_path, target)
        assert (target / terms.name).read_text() == "<b>Условия</b>"
        assert (target / policy.name).read_text() == "Privacy"


async def test_document_buttons_private_only(monkeypatch: pytest.MonkeyPatch) -> None:
    msg = Mock(spec=Message)
    msg.chat = Mock(type="private")
    msg.answer = AsyncMock()
    cb = Mock(message=msg, answer=AsyncMock())
    monkeypatch.setattr(service_info, "PRIVACY", "Policy")
    monkeypatch.setattr(service_info, "TERMS", "Terms")
    await on_privacy(cb)
    await on_terms(cb)
    assert [call.args[0] for call in msg.answer.await_args_list] == ["Policy", "Terms"]
    msg.chat.type = "group"
    await on_privacy(cb)
    await on_terms(cb)
    assert msg.answer.await_count == 2


async def test_user_menu_only_has_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service_info, "PRIVACY", "Policy")
    monkeypatch.setattr(service_info, "TERMS", "Terms")
    monkeypatch.setenv("DOBBY_ACCESS_MODE", "sales")
    bot = AsyncMock()
    config = Mock(locales=[], default_locale="ru")
    config.bot.owner_id = 1
    hub = Mock()
    hub.get_translator_by_locale.return_value.get.return_value = "Description"
    service = CommandService(bot, config, hub)
    await service.setup_commands()
    assert bot.set_my_commands.await_count == 2
    common, owner = bot.set_my_commands.await_args_list
    assert [item.command for item in common.kwargs["commands"]] == ["start"]
    names = {item.command for item in owner.kwargs["commands"]}
    assert {"start", "status"} <= names
    assert not {"privacy", "rules", "help"} & names
    await service.delete_commands()
    assert bot.delete_my_commands.await_count == 2
