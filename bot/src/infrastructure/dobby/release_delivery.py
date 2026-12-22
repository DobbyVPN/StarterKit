"""One durable high-water mark per user and channel, no subscriber history."""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup
from loguru import logger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .releases import APP, Release


async def subscribed(db: AsyncSession, user_id: int) -> bool:
    result = await db.scalar(
        text("""
        SELECT enabled FROM release_recipients WHERE user_id=:uid AND channel=:channel
    """),
        {"uid": user_id, "channel": APP},
    )
    return result is not False


async def set_alerts(db: AsyncSession, user_id: int, enabled: bool) -> None:
    await db.execute(
        text("""
        INSERT INTO release_recipients(user_id,channel,enabled,version)
        VALUES (:uid,:channel,:enabled,coalesce(
            (SELECT version FROM release_channels WHERE channel=:channel),'{}'))
        ON CONFLICT (user_id,channel) DO UPDATE SET enabled=excluded.enabled,
            version=greatest(release_recipients.version,excluded.version)
    """),
        {"uid": user_id, "channel": APP, "enabled": enabled},
    )
    await db.commit()


MSK = timezone(timedelta(hours=3))


def in_window(now: datetime | None = None) -> bool:
    local = (now or datetime.now(timezone.utc)).astimezone(MSK)
    return 10 <= local.hour < 22


async def remember(db: AsyncSession, release: Release) -> None:
    # First observation of the app establishes a silent baseline. Never roll back.
    await db.execute(
        text("""
        INSERT INTO release_channels(channel,version,announce,published,notes,assets)
        VALUES (:channel,:version,:announce,:published,:notes,:assets)
        ON CONFLICT (channel) DO UPDATE SET version=excluded.version,announce=true,
            published=excluded.published,notes=excluded.notes,assets=excluded.assets
        WHERE release_channels.version < excluded.version
    """),
        {
            "channel": release.repo,
            "version": release.version,
            "announce": release.repo != APP,
            "published": release.published,
            "notes": release.notes,
            "assets": sorted(release.assets),
        },
    )
    await db.commit()


async def pending(db: AsyncSession, repo: str) -> Release | None:
    row = (
        await db.execute(
            text("""
        SELECT version,published,notes,assets FROM release_channels
        WHERE channel=:repo AND announce
    """),
            {"repo": repo},
        )
    ).one_or_none()
    await db.commit()
    if row is None:
        return None
    tag = "v" + ".".join(map(str, row.version))
    return Release(repo, tag, row.published, row.notes, frozenset(row.assets))


def audience(app: bool) -> str:
    common = """u.telegram_id > 0 AND NOT u.is_blocked AND NOT u.is_bot_blocked"""
    if not app:
        return common + " AND u.telegram_id=:owner AND u.role='OWNER'"
    return (
        common
        + """ AND u.role='USER' AND u.telegram_id<>:owner
        AND u.created_at <= :published AND EXISTS (
            SELECT 1 FROM subscriptions s WHERE s.id=u.current_subscription_id
            AND s.user_id=u.id AND s.status='ACTIVE' AND s.expire_at>now()
            AND s.created_at <= :published
        )"""
    )


async def deliver(
    db: AsyncSession,
    bot: Bot,
    owner: int,
    release: Release,
    notice: tuple[str, InlineKeyboardMarkup],
) -> int:
    if not in_window():
        return 0
    eligible = audience(release.repo == APP)
    params: dict[str, Any] = {
        "channel": release.repo,
        "version": release.version,
        "published": release.published,
        "owner": owner,
    }
    targets = (
        (
            await db.execute(
                text(f"""
        SELECT u.id FROM users u LEFT JOIN release_recipients r
          ON r.user_id=u.id AND r.channel=:channel
        WHERE {eligible} AND (r.user_id IS NULL OR (r.enabled AND r.version < :version))
        ORDER BY u.id LIMIT 40
    """),
                params,
            )
        )
        .scalars()
        .all()
    )
    await db.commit()
    sent = 0
    for uid in targets:
        params["uid"] = uid
        # Reserve before sending. Concurrent jobs and ambiguous network failures must
        # not deliver twice. Recheck eligibility in case the user opted out.
        chat = await db.scalar(
            text(f"""
            WITH claimed AS (
                INSERT INTO release_recipients(user_id,channel,version)
                SELECT u.id,c.channel,c.version FROM users u,release_channels c
                WHERE u.id=:uid AND {eligible}
                  AND c.channel=:channel AND c.version=:version AND c.announce
                ON CONFLICT (user_id,channel) DO UPDATE SET version=excluded.version
                WHERE release_recipients.enabled AND release_recipients.version<excluded.version
                RETURNING user_id
            )
            SELECT telegram_id FROM users JOIN claimed ON users.id=claimed.user_id
        """),
            params,
        )
        await db.commit()
        if chat is None:
            continue
        try:
            # A delayed job or slow batch must not start another send after 22:00.
            if not in_window():
                await release_claim(db, params)
                break
            await bot.send_message(
                chat_id=chat,
                text=notice[0],
                reply_markup=notice[1],
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            sent += 1
        except TelegramRetryAfter:
            # Explicit refusal, safe to retry on a subsequent scheduled pass.
            await release_claim(db, params)
            break
        except (TelegramAPIError, TimeoutError):
            logger.warning("Release notice delivery unconfirmed, skipping duplicate retry")
        await asyncio.sleep(0.08)
    return sent


async def release_claim(db: AsyncSession, params: dict[str, Any]) -> None:
    await db.execute(
        text("""UPDATE release_recipients SET version='{}'
        WHERE user_id=:uid AND channel=:channel AND version=:version AND enabled"""),
        params,
    )
    await db.commit()
