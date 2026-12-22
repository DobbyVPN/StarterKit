from typing import Optional

from adaptix import Retort
from adaptix.conversion import ConversionRetort
from loguru import logger
from sqlalchemy import Numeric, cast, column, delete, func, select, table
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import AdLinkDao
from src.application.dto import AdLinkDto, AdLinkStatsDto
from src.core.enums import TransactionStatus
from src.infrastructure.database.models import AdLink
from src.infrastructure.database.models.transaction import Transaction
from src.infrastructure.database.models.user import User


class AdLinkDaoImpl(AdLinkDao):
    def __init__(
        self,
        session: AsyncSession,
        retort: Retort,
        conversion_retort: ConversionRetort,
    ) -> None:
        self.session = session
        self.retort = retort
        self.conversion_retort = conversion_retort

        self._to_dto = self.conversion_retort.get_converter(AdLink, AdLinkDto)
        self._to_dto_list = self.conversion_retort.get_converter(list[AdLink], list[AdLinkDto])

    async def create(self, link: AdLinkDto) -> AdLinkDto:
        data = self.retort.dump(link)
        data.pop("id", None)
        db_link = AdLink(**data)
        self.session.add(db_link)
        await self.session.flush()
        logger.debug(f"AdLink '{link.name}' created with code '{link.code}'")
        return self._to_dto(db_link)

    async def get_by_id(self, link_id: int) -> Optional[AdLinkDto]:
        db_link = await self.session.get(AdLink, link_id)
        return self._to_dto(db_link) if db_link else None

    async def get_by_code(self, code: str) -> Optional[AdLinkDto]:
        stmt = select(AdLink).where(AdLink.code == code)
        db_link = await self.session.scalar(stmt)
        if db_link:
            logger.debug(f"AdLink with code '{code}' found")
        return self._to_dto(db_link) if db_link else None

    async def get_all(self) -> list[AdLinkDto]:
        stmt = select(AdLink).order_by(AdLink.created_at.desc())
        result = await self.session.scalars(stmt)
        db_links = list(result.all())
        logger.debug(f"Retrieved {len(db_links)} ad links")
        return self._to_dto_list(db_links)

    async def update(self, link: AdLinkDto) -> Optional[AdLinkDto]:
        db_link = await self.session.get(AdLink, link.id)
        if not db_link:
            logger.warning(f"AdLink id={link.id} not found for update")
            return None
        for key, value in link.changed_data.items():
            if hasattr(db_link, key):
                setattr(db_link, key, value)
        await self.session.flush()
        logger.debug(f"AdLink id={link.id} updated")
        return self._to_dto(db_link)

    async def delete(self, link_id: int) -> bool:
        stmt = delete(AdLink).where(AdLink.id == link_id).returning(AdLink.id)
        result = await self.session.execute(stmt)
        deleted = result.scalar_one_or_none()
        if deleted:
            logger.debug(f"AdLink id={link_id} deleted")
            return True
        logger.debug(f"AdLink id={link_id} not found for deletion")
        return False

    async def get_stats(self, link_id: int) -> AdLinkStatsDto:
        # Trial eligibility also expires on a direct purchase. Only a recorded
        # activation survives conversion of a trial subscription in place.
        milestones = table("customer_milestones", column("user_id"), column("trial_at"))
        amount = cast(Transaction.pricing["final_amount"].as_string(), Numeric)
        paid = (
            select(
                Transaction.user_id,
                Transaction.updated_at,
                Transaction.currency,
                amount.label("amount"),
            )
            .join(User, User.id == Transaction.user_id)
            .where(
                User.ad_link_id == link_id,
                Transaction.status == TransactionStatus.COMPLETED,
                Transaction.is_test.is_(False),
                amount > 0,
            )
            .subquery()
        )

        # Count each buyer once. Renewals contribute to revenue, not conversions.
        buyers_by_user = (
            select(paid.c.user_id, func.min(paid.c.updated_at).label("first_paid_at"))
            .group_by(paid.c.user_id)
            .subquery()
        )
        trial_at = milestones.c.trial_at
        first_paid_at = buyers_by_user.c.first_paid_at
        counts = (
            select(
                func.count(User.id),
                func.count(trial_at),
                func.count(first_paid_at),
                func.count().filter(trial_at <= first_paid_at),
            )
            .select_from(User)
            .outerjoin(milestones, milestones.c.user_id == User.id)
            .outerjoin(buyers_by_user, buyers_by_user.c.user_id == User.id)
            .where(User.ad_link_id == link_id)
        )
        registrations, trials, buyers, trial_buyers = (await self.session.execute(counts)).one()

        amounts_stmt = select(paid.c.currency, func.sum(paid.c.amount).label("total")).group_by(
            paid.c.currency
        )
        amounts_rows = (await self.session.execute(amounts_stmt)).mappings().all()

        revenue: dict[str, float] = {
            row["currency"].symbol: float(row["total"] or 0) for row in amounts_rows
        }

        return AdLinkStatsDto(
            registrations=registrations,
            trials=trials,
            buyers=buyers,
            trial_buyers=trial_buyers,
            revenue=revenue,
        )
