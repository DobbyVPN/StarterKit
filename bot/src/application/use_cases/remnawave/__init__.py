from typing import Final

from src.application.common import Interactor

from .commands.management import (
    DeleteUserAllDevices,
    DeleteUserDevice,
    ReissueSubscription,
    ReissueUserSubscription,
    ResetUserTraffic,
)

REMNAWAVE_USE_CASES: Final[tuple[type[Interactor], ...]] = (
    DeleteUserDevice,
    DeleteUserAllDevices,
    ResetUserTraffic,
    ReissueSubscription,
    ReissueUserSubscription,
)
