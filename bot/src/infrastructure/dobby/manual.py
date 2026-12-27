"""All decisions lock the recipient and consume a single menu revision."""

from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import bindparam, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from src.application.common.dao import SubscriptionDao
from src.application.dto import PlanSnapshotDto, SubscriptionDto
from src.core.enums import AuthType, Locale, PlanType, Role, SubscriptionStatus
from src.core.seller import manual, requests_enabled
from src.core.utils.converters import days_to_datetime
from src.core.utils.time import datetime_now
from src.infrastructure.database.models import User
from src.infrastructure.database.models.portable import timestamp_type
from src.infrastructure.dobby.config import DobbyConfig
from src.infrastructure.dobby.links import TemplateLinkProvider, is_key_issued


class AccessError(ValueError):
    pass


def recipient_filter(ref: str) -> ColumnElement[bool]:
    # Keep Telegram IDs and bot-managed internal IDs in separate namespaces.
    local = ref.startswith("m")
    number = ref[1:] if local else ref
    if not number.isascii() or not number.isdigit() or not 0 < int(number) < 2**63:
        raise AccessError("Проверьте номер пользователя.")
    if local:
        return (
            (User.id == int(number))
            & (User.auth_type == AuthType.MANUAL)
            & User.telegram_id.is_(None)
        )
    return User.telegram_id == int(number)


async def create_account(db: AsyncSession, owner: int, actor: int, label: str) -> str:
    if not manual() or owner != actor:
        raise PermissionError
    name = " ".join(label.split())
    if not 1 <= len(name) <= 64 or not name.isprintable():
        raise AccessError("Укажите имя длиной до 64 символов.")
    local = db.get_bind().dialect.name == "sqlite"
    if local:
        # SQLite lower() is ASCII-only. Reserve the writer for the Unicode name check.
        duplicate = await db.scalar(
            select(User.id)
            .where(
                User.auth_type == AuthType.MANUAL, func.manual_fold(User.name) == name.casefold()
            )
            .execution_options(reserve_writer=True)
        )
        if duplicate is not None:
            raise AccessError("Такое имя уже есть. Найдите пользователя в списке или уточните имя.")
    uid = await db.scalar(
        (sqlite_insert(User) if local else insert(User))
        .values(
            name=name,
            auth_type=AuthType.MANUAL,
            role=Role.USER,
            language=Locale.RU,
            personal_discount=0,
            purchase_discount=0,
            points=0,
            referral_code=uuid4().hex,
            is_blocked=False,
            is_bot_blocked=False,
            is_rules_accepted=False,
            is_trial_available=False,
        )
        .on_conflict_do_nothing()
        .returning(User.id)
    )
    if uid is None:
        raise AccessError("Такое имя уже есть. Найдите пользователя в списке или уточните имя.")
    await db.commit()
    return f"m{uid}"


async def state(db: AsyncSession, uid: int) -> tuple[str, int]:
    row = (
        await db.execute(
            text("SELECT state, revision FROM manual_access WHERE user_id=:uid"), {"uid": uid}
        )
    ).first()
    return (row[0], row[1]) if row else ("", 0)


async def decide(  # noqa: C901
    db: AsyncSession,
    subscriptions: SubscriptionDao,
    cfg: DobbyConfig,
    owner: int,
    actor: int,
    recipient: int | str,
    version: int,
    action: str,
) -> None:
    if not manual() or (actor != owner and action != "request"):
        raise PermissionError
    target = await db.scalar(
        select(User)
        .where(recipient_filter(str(recipient)))
        .with_for_update()
        .execution_options(populate_existing=True, reserve_writer=True)
    )
    if not target:
        raise AccessError("Пользователь не найден.")
    current, revision = await state(db, target.id)
    previous = await subscriptions.get_current(target.id)
    if action == "request":
        if not requests_enabled() or actor != target.telegram_id or target.is_blocked:
            raise PermissionError
        if current == "pending" or (previous and previous.is_active):
            raise AccessError("Заявка или активный доступ уже есть.")
        result = "pending"
    else:
        if target.is_blocked and action != "revoke":
            raise PermissionError
        if action == "deny" and current == "pending":
            result = "denied"
        elif action == "revoke" and previous and previous.is_active:
            result = "revoked"
        elif action.isascii() and action.isdigit() and 0 <= int(action) <= 3650:
            result = "granted"
        else:
            raise AccessError("Проверьте действие и срок от 0 до 3650 дней.")
    if revision != version:
        raise AccessError("Карточка устарела. Обновите список.")
    if result == "granted":
        days = int(action)
        active = previous if previous and previous.is_active else None
        key = UUID(str(active.user_remna_id)) if active else uuid4()
        url = TemplateLinkProvider(cfg.subscription_url_template).url_for(key)
        if not cfg.sftp_host or not url.startswith("https://") or not is_key_issued(url):
            raise AccessError("Сначала настройте SFTP и адрес подписки.")
        expiry = days_to_datetime(days)
        if active and days:
            if active.expire_at.year >= days_to_datetime(0).year:
                raise AccessError("Бессрочный доступ уже выдан.")
            expiry = active.expire_at + timedelta(days=days)
        plan = PlanSnapshotDto(
            id=-1,
            name="Доступ по решению администратора",
            type=PlanType.UNLIMITED,
            traffic_limit=0,
            device_limit=0,
            duration=days,
        )
        if previous:
            await subscriptions.update_status(
                subscription_id=previous.id, status=SubscriptionStatus.DELETED
            )
        await subscriptions.create(
            SubscriptionDto(
                user_remna_id=key,
                traffic_limit=0,
                device_limit=0,
                traffic_limit_strategy=plan.traffic_limit_strategy,
                expire_at=expiry,
                url=url,
                plan_snapshot=plan,
            ),
            target.id,
        )
        target.is_trial_available = False
    elif result == "revoked" and previous:
        await subscriptions.update_status(
            subscription_id=previous.id, status=SubscriptionStatus.DISABLED
        )
    await db.execute(
        text("""INSERT INTO manual_access(user_id, revision, state, decided_by, changed_at)
        VALUES (:uid,:revision,:state,:actor,:now)
        ON CONFLICT (user_id) DO UPDATE SET revision=excluded.revision,state=excluded.state,
        decided_by=excluded.decided_by,changed_at=excluded.changed_at""").bindparams(
            bindparam("now", type_=timestamp_type)
        ),
        {
            "uid": target.id,
            "revision": revision + 1,
            "state": result,
            "actor": actor,
            "now": datetime_now(),
        },
    )
    await db.commit()
