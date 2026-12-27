from datetime import timedelta
from typing import cast

from aiogram import Dispatcher
from aiogram.fsm.storage.base import DefaultKeyBuilder
from aiogram.fsm.storage.redis import RedisStorage
from aiogram_dialog import BgManagerFactory, setup_dialogs
from loguru import logger
from redis.asyncio import Redis

from src.core.config import AppConfig
from src.core.seller import require_sales
from src.infrastructure.common import json
from src.infrastructure.database.local_state import LocalState
from src.telegram.filters import setup_global_filters
from src.telegram.message_manager import MessageManager
from src.telegram.middlewares import setup_middlewares
from src.telegram.middlewares.user import UserMiddleware
from src.telegram.routers import setup_routers


def get_dispatcher(config: AppConfig) -> Dispatcher:
    require_sales()
    path = config.database.sqlite_path
    client = cast(Redis, LocalState(path)) if path is not None else Redis.from_url(config.redis.dsn)
    storage = RedisStorage(
        redis=client,
        key_builder=DefaultKeyBuilder(
            with_bot_id=True,
            with_destiny=True,
        ),
        json_loads=json.decode,
        json_dumps=lambda obj: json.encode(obj).decode(),
        state_ttl=timedelta(days=7),
        data_ttl=timedelta(days=7),
    )

    dispatcher = Dispatcher(storage=storage, config=config)
    logger.info("Initialized Dispatcher with persistent storage")
    return dispatcher


def get_dispatcher_preview() -> Dispatcher:
    return get_dispatcher(AppConfig())


def get_bg_manager_factory(dispatcher: Dispatcher) -> BgManagerFactory:
    bg_manager_factory = setup_dialogs(router=dispatcher, message_manager=MessageManager())
    logger.info("Dispatcher dialogs have been configured")
    return bg_manager_factory


def setup_dispatcher(dispatcher: Dispatcher) -> None:
    setup_middlewares(dispatcher)
    setup_global_filters(dispatcher)
    setup_routers(dispatcher)
    logger.info("Dispatcher layers have been configured")


def setup_worker_dispatcher(dispatcher: Dispatcher) -> None:
    # Background redirects (e.g. Subscription:SUCCESS) start dialogs via bg_manager, which
    # emit AIOGD_UPDATE. Dialog getters rely on USER_KEY, so UserMiddleware must populate it.
    UserMiddleware().setup_outer(dispatcher)
    setup_routers(dispatcher)
    logger.info("Worker dispatcher routers have been configured")
