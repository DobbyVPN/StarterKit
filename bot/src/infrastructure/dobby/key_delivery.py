import time
from uuid import UUID

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common import Notifier
from src.application.common.dao import SubscriptionDao, UserDao
from src.application.common.uow import UnitOfWork
from src.application.dto import MessagePayloadDto
from src.core.constants import GOTO_PREFIX
from src.core.enums import Role
from src.core.seller import manual, owner_only
from src.telegram.states import MainMenu

from .export_job import Held
from .health import ready_sample
from .key_delay import Action, advance
from .links import SubscriptionLinkProvider
from .signals import enabled

# Callback of the owner's "upload anyway" button on a held key list: prefix + list digest.
CONFIRM_UPLOAD_PREFIX = "dobby_keys_confirm:"


def key_ready_keyboard(url: str) -> InlineKeyboardMarkup:
    copy = (
        InlineKeyboardButton(text="btn-connect.copy-key", copy_text=CopyTextButton(text=url))
        if 0 < len(url) <= 256
        else None
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            *([[copy]] if copy else []),
            [
                InlineKeyboardButton(
                    text="btn-menu.download",
                    callback_data="apps" if manual() else f"{GOTO_PREFIX}{MainMenu.DOWNLOAD.state}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="btn-back.menu",
                    callback_data="me" if manual() else f"{GOTO_PREFIX}{MainMenu.MAIN.state}",
                )
            ],
        ]
    )


class KeyDeliveryNotices:
    """What happens when a link starts to open, or when links do not open for too long."""

    def __init__(
        self,
        uow: UnitOfWork,
        subscription_dao: SubscriptionDao,
        user_dao: UserDao,
        links: SubscriptionLinkProvider,
        notifier: Notifier,
        metrics: Redis | None = None,
    ) -> None:
        self.uow = uow
        self.subscription_dao = subscription_dao
        self.user_dao = user_dao
        self.links = links
        self.notifier = notifier
        self.metrics = metrics

    async def on_wait(
        self, session: AsyncSession, login: UUID, elapsed: float, ready: bool
    ) -> bool:
        if manual() and owner_only():
            return False
        action, user_id = await advance(session, login, elapsed, ready)
        if user_id is not None and action in (Action.WARN, Action.PROMISE):
            user = await self.user_dao.get_by_id(user_id)
            if user:
                await self.notifier.notify_user(
                    user,
                    payload=MessagePayloadDto(
                        i18n_key="ntf-key-delayed" if action == Action.WARN else "ntf-key-promised",
                        delete_after=None,
                    ),
                )
        return action == Action.CREDIT

    async def on_live(self, login: UUID, credited: bool = False) -> None:
        ready_at = time.time()
        # The login stays the same across a user's subscriptions: find the user, then the
        # current subscription, and give its link.
        any_subscription = await self.subscription_dao.get_by_remna_id(login)
        if any_subscription is None or not any_subscription.user_id:
            return
        subscription = await self.subscription_dao.get_current(any_subscription.user_id)
        if subscription is None or UUID(str(subscription.user_remna_id)) != login:
            return
        url = self.links.url_for(login)
        if subscription.url != url:
            # Subscriptions made before the link template was set keep an old placeholder.
            async with self.uow:
                subscription.url = url
                await self.subscription_dao.update(subscription)
                await self.uow.commit()
        user = await self.user_dao.get_by_id(subscription.user_id)
        if manual() and (
            owner_only()
            or not subscription.is_active
            or not user
            or user.is_blocked
            or user.telegram_id is None
        ):
            return
        if user is None:
            return
        if self.metrics is not None:
            await ready_sample(self.metrics, subscription.created_at, ready_at)
        sent = await self.notifier.notify_user(
            user,
            payload=MessagePayloadDto(
                i18n_key="ntf-key-credited" if credited else "ntf-subscription.key-ready",
                i18n_kwargs={"sub_key": url},
                reply_markup=key_ready_keyboard(url),
                delete_after=None,
            ),
        )
        if sent is not None:
            logger.info("Key message accepted by Telegram")

    async def on_stuck(self, count: int) -> None:
        await self.notifier.notify_admins(
            MessagePayloadDto(
                i18n_key="ntf-admin.keys-not-live",
                i18n_kwargs={"count": count},
                delete_after=None,
            ),
            roles=[Role.DEV, Role.ADMIN] if enabled() else [Role.OWNER, Role.DEV, Role.ADMIN],
        )

    async def on_upload_outage(self, minutes: int) -> None:
        await self.notifier.notify_admins(
            MessagePayloadDto(
                i18n_key="ntf-admin.keys-upload-failing",
                i18n_kwargs={"minutes": minutes},
                delete_after=None,
            ),
            roles=[Role.OWNER],
        )

    async def on_upload_recovered(self, minutes: int) -> None:
        await self.notifier.notify_admins(
            MessagePayloadDto(
                i18n_key="ntf-admin.keys-upload-recovered",
                i18n_kwargs={"minutes": minutes},
                delete_after=None,
            ),
            roles=[Role.OWNER],
        )

    async def on_hold(self, held: Held) -> None:
        """The bot did not upload the key list; the owner decides."""
        if held.empty_database:
            payload = MessagePayloadDto(
                i18n_key="ntf-admin.keys-list-empty",
                i18n_kwargs={"before": held.before},
                delete_after=None,
            )
        else:
            payload = MessagePayloadDto(
                i18n_key="ntf-admin.keys-large-drop",
                i18n_kwargs={"removed": held.removed, "before": held.before},
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text="btn-admin.keys-upload-anyway",
                                callback_data=f"{CONFIRM_UPLOAD_PREFIX}{held.digest}",
                            )
                        ]
                    ]
                ),
                delete_after=None,
            )
        await self.notifier.notify_admins(payload, roles=[Role.OWNER])
