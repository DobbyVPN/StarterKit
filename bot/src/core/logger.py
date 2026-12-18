import inspect
import logging
import sys
from collections import deque
from typing import TYPE_CHECKING, Final, Union

from loguru import logger

from src.core.runtime import LOG_DIR, LogConfig
from src.core.safe_log import structural

if TYPE_CHECKING:
    from src.core.config import AppConfig

LOG_BUFFER_CAPACITY: Final[int] = 200
LOG_FILENAME: Final[str] = "diagnostics.log"
LOG_ENCODING: Final[str] = "utf-8"
LOG_FORMAT: Final[str] = (
    "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level} | {name}:{line} | {message}"
)


class LogBuffer:
    def __init__(self, capacity: int = LOG_BUFFER_CAPACITY) -> None:
        self._records: deque[str] = deque(maxlen=capacity)

    def write(self, message: str) -> None:
        self._records.append(message.rstrip())

    def get_context(self, lines: int = 100) -> str:
        records = list(self._records)
        return "\n".join(records[-lines:])


log_buffer = LogBuffer()


class InterceptHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: Union[str, int] = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame, depth = inspect.currentframe(), 0
        while frame:
            filename = frame.f_code.co_filename
            is_logging = filename == logging.__file__
            is_frozen = "importlib" in filename and "_bootstrap" in filename
            if depth > 0 and not (is_logging or is_frozen):
                break
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def setup_logger(config: "AppConfig") -> None:
    setup_log_sinks(config.log)


def setup_log_sinks(log: LogConfig) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger.remove()
    logger.configure(patcher=structural)
    level = str(log.level)
    if level in ("DEBUG", "NOTSET", "TRACE"):
        level = "INFO"

    logger.add(
        sink=sys.stderr,
        level=level,
        format=LOG_FORMAT,
        colorize=False,
    )

    if log.to_file:
        logger.add(
            sink=LOG_DIR / LOG_FILENAME,
            level=level,
            format=LOG_FORMAT,
            rotation=log.rotation,
            retention=log.retention,
            compression=log.compression,
            encoding=LOG_ENCODING,
        )

    logger.add(
        sink=log_buffer.write,
        level=level,
        format=LOG_FORMAT,
        colorize=False,
    )

    intercept_handler = InterceptHandler()
    logging.basicConfig(handlers=[intercept_handler], level=logging.INFO, force=True)

    for logger_name in (
        "uvicorn",
        "uvicorn.error",
        "uvicorn.access",
        "fastapi",
    ):
        logging.getLogger(logger_name).handlers = [intercept_handler]

    # logging.getLogger("httpx").propagate = False
    # logging.getLogger("httpx").level = logging.WARNING
