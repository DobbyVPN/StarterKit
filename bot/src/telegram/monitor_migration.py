"""Only Telegram can identify the successor. Only the owner can approve it."""

from aiogram import Bot
from aiogram.exceptions import TelegramMigrateToChat
from redis.asyncio import Redis

from src.monitoring.observer import Plan
from src.monitoring.route import activation, approval_key, destination, fingerprint, matches_target


async def successor(bot: Bot, plan: Plan) -> int | None:
    if plan.topic is not None:
        return None
    try:
        await bot.get_chat_member_count(chat_id=plan.chat)
    except TelegramMigrateToChat as exc:
        target = destination(plan, f":{exc.migrate_to_chat_id}")
        return target.chat
    return None


async def validate_successor(bot: Bot, plan: Plan, chat: int) -> None:
    expected = destination(plan, f":{chat}")
    target = await bot.get_chat(chat_id=chat)
    if target.type != "supergroup" or not matches_target(expected, target):
        raise ValueError
    owner = await bot.get_chat_member(chat_id=chat, user_id=plan.owner)
    member = await bot.get_chat_member(chat_id=chat, user_id=plan.bot)
    if owner.status not in ("creator", "administrator"):
        raise ValueError
    if member.status != "administrator" and not (
        member.status == "member" and target.permissions and target.permissions.can_send_messages
    ):
        raise ValueError


async def check_migration(bot: Bot, redis: Redis, plan: Plan, session: str) -> None:
    if plan.topic is not None or destination(plan, session) != plan:
        return
    key = f"monitor:migration:{fingerprint(plan).decode()}"
    if not await redis.set(key + ":probe", "1", nx=True, ex=600):
        return
    new = await successor(bot, plan)
    if new is None or activation(plan, await redis.get(approval_key(plan.bot))) != session:
        return
    if not await redis.set(f"{key}:{new}", "1", nx=True, ex=86400):
        return
    try:
        await bot.send_message(
            chat_id=plan.owner,
            text=(
                "🔔 Telegram преобразовал группу мониторинга в супергруппу.\n"
                f"Прежний ID — {plan.chat}. Новый ID — {new}.\n\n"
                "Чтобы возобновить уведомления, подтвердите переход в личном чате бота "
                f"командой <code>/monitor_on {new}</code>.\n"
                "Группа должна быть закрытой, без тем. Проверьте право бота писать в неё."
            ),
            parse_mode="HTML",
            protect_content=True,
        )
    except Exception:
        await redis.delete(f"{key}:{new}")
        raise
