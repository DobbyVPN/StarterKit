from datetime import datetime
from typing import Any
from uuid import UUID

from remnapy.enums.users import TrafficLimitStrategy
from sqlalchemy import ARRAY, Enum, Integer
from sqlalchemy import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, registry

from src.core.enums import (
    BroadcastAudience,
    BroadcastMessageStatus,
    BroadcastStatus,
    Currency,
    Locale,
    PaymentGatewayType,
    PlanAvailability,
    PlanType,
    PromocodeAvailability,
    PromocodeRewardType,
    PurchaseType,
    ReferralAccrualStrategy,
    ReferralLevel,
    ReferralRewardStrategy,
    ReferralRewardType,
    Role,
    SubscriptionStatus,
    TransactionStatus,
)

from .portable import SQLiteSquads, SQLiteUUID, document_type, timestamp_type

mapper_registry = registry(
    type_annotation_map={
        int: Integer,
        dict[str, Any]: document_type,
        UUID: PG_UUID().with_variant(SQLiteUUID(), "sqlite"),
        list[UUID]: ARRAY(PG_UUID).with_variant(SQLiteSquads(), "sqlite"),
        datetime: timestamp_type,
        #
        Locale: Enum(Locale, name="locale"),
        Role: Enum(Role, name="user_role"),
        Currency: Enum(Currency, name="currency"),
        PaymentGatewayType: Enum(PaymentGatewayType, name="payment_gateway_type"),
        PurchaseType: Enum(PurchaseType, name="purchase_type"),
        TransactionStatus: Enum(TransactionStatus, name="transaction_status"),
        SubscriptionStatus: Enum(SubscriptionStatus, name="subscription_status"),
        TrafficLimitStrategy: Enum(TrafficLimitStrategy, name="plan_traffic_limit_strategy"),
        PlanAvailability: Enum(PlanAvailability, name="plan_availability"),
        PlanType: Enum(PlanType, name="plan_type"),
        BroadcastStatus: Enum(BroadcastStatus, name="broadcast_status"),
        BroadcastAudience: Enum(BroadcastAudience, name="broadcast_audience"),
        BroadcastMessageStatus: Enum(BroadcastMessageStatus, name="broadcast_message_status"),
        ReferralAccrualStrategy: Enum(ReferralAccrualStrategy, name="referral_accrual_strategy"),
        ReferralLevel: Enum(ReferralLevel, name="referral_level"),
        ReferralRewardStrategy: Enum(ReferralRewardStrategy, name="referral_reward_strategy"),
        ReferralRewardType: Enum(ReferralRewardType, name="referral_reward_type"),
        PromocodeRewardType: Enum(PromocodeRewardType, name="promocode_reward_type"),
        PromocodeAvailability: Enum(PromocodeAvailability, name="promocode_availability"),
    }
)


class BaseSql(DeclarativeBase):
    registry = mapper_registry
