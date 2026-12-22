from dishka.integrations.taskiq import FromDishka, inject
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.seller import manual
from src.infrastructure.dobby.config import DobbyConfig
from src.infrastructure.dobby.release_delivery import remember
from src.infrastructure.dobby.releases import APP, latest
from src.infrastructure.taskiq.broker import broker
from src.infrastructure.taskiq.schedules import PERIODIC


@broker.task(**PERIODIC["app_updates:check_app_update"])
@inject(patch_module=True)
async def check_app_update(
    db: FromDishka[AsyncSession],
    dobby: FromDishka[DobbyConfig],
) -> None:
    if manual() or dobby.releases_repository != APP:
        return
    release = await latest(APP)
    if release:
        await remember(db, release)
