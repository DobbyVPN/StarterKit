import base64
import logging
from copy import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from loguru import logger

from src.core import logger as module
from src.core.safe_log import export
from src.telegram.routers.dashboard.remnashop.handlers import send_log_report
from src.telegram.service_info import public_text


def test_structural_logs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(module, "LOG_DIR", tmp_path)
    monkeypatch.setattr(module, "log_buffer", module.LogBuffer())
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: None)
    secret = "123456789 test@example.org https://example.org/keys/abcdef token"
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi"):
        monkeypatch.setattr(logging.getLogger(name), "handlers", [])

    # Isolate logger changes from other tests.
    local = copy(logger)
    local._core = type(logger._core)()
    monkeypatch.setattr(module, "logger", local)
    module.setup_logger(
        SimpleNamespace(
            log=SimpleNamespace(
                level="DEBUG", to_file=True, rotation="100MB", retention="3 days", compression="zip"
            )
        )
    )
    local.debug(secret)
    local.info(secret)
    try:
        raise ValueError(secret)
    except ValueError:
        local.exception(secret)
    local.remove()
    path = tmp_path / module.LOG_FILENAME
    for data in (path.read_text(), module.log_buffer.get_context(), capsys.readouterr().err):
        assert "ValueError" in data and "DEBUG" not in data
        assert all(word not in data for word in secret.split())
    with path.open("ab") as stream:
        stream.write(secret.encode())
    assert b"INFO" in export(path, False)
    assert b"INFO" not in export(path, True)
    assert b"ValueError" in export(path, True)
    assert b"example" not in export(path, False)


@pytest.mark.asyncio
async def test_delivery(tmp_path):
    path = tmp_path / "test.log"
    path.write_text("raw secret\n2026-01-01 12:00:00.000 | ERROR | src.main:7 | ValueError\n")
    user = object()
    notify = AsyncMock()
    get_logs = AsyncMock(return_value=SimpleNamespace(path=path, display_name="test.log"))
    await send_log_report(user, True, notify, get_logs)
    get_logs.assert_awaited_once_with(user)
    kwargs = notify.notify_user.await_args.kwargs
    assert kwargs["user"] is user
    payload = kwargs["payload"]
    assert payload.delete_after == 300
    assert payload.media.filename.startswith("errors-")
    content = base64.b64decode(payload.media.value)
    assert b"ValueError" in content and b"secret" not in content


def test_public_info(tmp_path):
    path = tmp_path / "terms.html"
    (tmp_path / "terms.draft.html").write_text("private draft")
    assert public_text(path) == ""
    path.write_text("<b>Условия</b>")
    assert public_text(path) == "<b>Условия</b>"
    path.write_text("x" * 4097)
    with pytest.raises(ValueError):
        public_text(path)
