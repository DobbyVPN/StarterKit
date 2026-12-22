"""Only structural fields may cross the diagnostics boundary."""

from __future__ import annotations

import re
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from loguru import Record
from collections import deque
from pathlib import Path


class StartupStage(Enum):
    SERVICES = "services"
    DEFAULTS = "defaults"
    DEPENDENCIES = "dependencies"
    BOT_INFO = "bot_info"
    SETTINGS = "settings"
    WEBHOOK = "webhook"
    COMMANDS = "commands"
    DISPATCHER = "dispatcher"
    POLLING = "polling"
    NOTICES = "notices"
    EVENTS = "events"


KIND = (
    r"(?:TelegramRetryAfter|TelegramBadRequest|TelegramEntityTooLarge|TelegramMigrateToChat"
    r"|[A-Za-z_]{1,70}(?:Error|Exception|Timeout))"
)
LINE = re.compile(
    rb"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} \| "
    rb"(INFO|SUCCESS|WARNING|ERROR|CRITICAL) \| "
    rb"(?:src(?:\.[a-zA-Z_]\w*)*|external):\d{1,7} \| "
    rb"(?:event|" + KIND.encode("ascii") + rb")"
)


def error_kind(exc: BaseException) -> str:
    name = type(exc).__name__
    return name if re.fullmatch(KIND, name) else "OtherError"


def structural(record: Record) -> None:
    name = record["name"] or ""
    if not re.fullmatch(r"src(?:\.[a-zA-Z_]\w*)*", name, re.ASCII):
        record["name"] = "external"
    stage = record["extra"].get("startup_stage")
    if isinstance(stage, StartupStage):
        record["name"] = f"src.startup.{stage.value}"
    exc = record["exception"]
    record["message"] = error_kind(exc.value) if exc and exc.value else "event"
    kind = record["extra"].get("startup_kind")
    if isinstance(stage, StartupStage) and isinstance(kind, str) and re.fullmatch(KIND, kind):
        record["message"] = kind
    record["exception"] = None


def export(path: Path, errors: bool) -> bytes:
    # Bound memory and scanning time. Never return free-form lines, even from old files.
    rows: deque[bytes] = deque(maxlen=2000)
    with path.open("rb") as stream:
        end = stream.seek(0, 2)
        start = max(0, end - 4 * 1024 * 1024)
        stream.seek(start)
        lines = stream.read(end - start).splitlines()
    for line in lines[1 if start else 0 :]:
        match = LINE.fullmatch(line)
        if match and (not errors or match[1] in (b"ERROR", b"CRITICAL")):
            rows.append(line)
    return b"\n".join(rows) or "В выбранной части журнала нет записей.".encode()
