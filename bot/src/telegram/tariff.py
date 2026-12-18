"""Optional RUB editor. The checkout still uses the stored price unchanged."""

import re
from decimal import Decimal

from src.application.dto import PlanDto, PlanDurationDto
from src.core.branding import ROOT, load_map
from src.core.enums import Currency

RUB_EDITOR = load_map(ROOT / "tariffs.json").get("currency") == "RUB"


def parse_rubles(text: str, trial: bool = False) -> Decimal:
    value = text.strip().replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,2})?", value):
        raise ValueError
    price = Decimal(value)
    if (price == 0) != trial:
        raise ValueError
    return price


def parse_term(text: str, trial: bool) -> tuple[int, Decimal]:
    days, amount = text.split()
    if not re.fullmatch(r"[1-9][0-9]{0,3}", days):
        raise ValueError
    return int(days), parse_rubles(amount, trial)


def rubles(term: PlanDurationDto) -> Decimal | None:
    return next((p.price for p in term.prices if p.currency == Currency.RUB), None)


def valid_terms(plan: PlanDto) -> bool:
    if not plan.durations or (plan.is_trial and len(plan.durations) != 1):
        return False
    for term in plan.durations:
        amount = rubles(term)
        if amount is None or amount < 0 or (amount == 0) != plan.is_trial:
            return False
    return len({t.days for t in plan.durations}) == len(plan.durations)


def saving(plan: PlanDto, term: PlanDurationDto) -> str:
    # Only compare durations of the same product. Do not mix in personal discounts.
    base = plan.get_duration(30)
    if plan.is_trial or base is None or term.days <= 30:
        return ""
    price, monthly = rubles(term), rubles(base)
    if not price or not monthly or min(price, monthly) < 0:
        return ""
    periods = Decimal(12) if term.days == 365 else Decimal(term.days) / 30
    percent = int((1 - price / (monthly * periods)) * 100)
    return f" · −{percent}%" if percent > 0 else ""


def term_label(plan: PlanDto, term: PlanDurationDto, amount: Decimal | None = None) -> str:
    n = term.days
    suffix = (
        "дней"
        if 11 <= n % 100 <= 14
        else {1: "день", 2: "дня", 3: "дня", 4: "дня"}.get(n % 10, "дней")
    )
    days = f"{n} {suffix}" if n else "Бессрочно"
    price = rubles(term) if amount is None else amount
    if price is None:
        return days + " · нет цены"
    value = format(price, ",.2f").replace(",", " ").removesuffix(".00").replace(".", ",")
    return f"{days} · {value} ₽" + (saving(plan, term) if price else "")


def current_offer(old: PlanDto, fresh: PlanDto | None, days: int) -> bool:
    if fresh is None or not fresh.is_active or old.id != fresh.id:
        return False
    before, after = old.get_duration(days), fresh.get_duration(days)
    return (
        before is not None
        and after is not None
        and rubles(before) is not None
        and rubles(before) == rubles(after)
        and old.is_trial == fresh.is_trial
        and old.type == fresh.type
        and old.traffic_limit == fresh.traffic_limit
        and old.device_limit == fresh.device_limit
        and old.availability == fresh.availability
    )
