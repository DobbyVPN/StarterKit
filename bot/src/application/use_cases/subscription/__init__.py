from typing import Final

from src.application.common import Interactor

from .commands.management import (
    AddSubscriptionDuration,
    DeleteSubscription,
    DisableTrialSubscription,
    EnableTrialSubscription,
    ToggleSubscriptionStatus,
    UpdateDeviceLimit,
    UpdateTrafficLimit,
)
from .commands.purchase import ActivateTrialSubscription, PurchaseSubscription
from .commands.set_plan import SetUserSubscription
from .queries.match import MatchSubscription

SUBSCRIPTION_USE_CASES: Final[tuple[type[Interactor], ...]] = (
    ToggleSubscriptionStatus,
    DeleteSubscription,
    UpdateTrafficLimit,
    UpdateDeviceLimit,
    AddSubscriptionDuration,
    DisableTrialSubscription,
    EnableTrialSubscription,
    MatchSubscription,
    SetUserSubscription,
    ActivateTrialSubscription,
    PurchaseSubscription,
)
