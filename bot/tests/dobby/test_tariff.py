from decimal import Decimal

import pytest

from src.application.dto import PlanDto, PlanDurationDto, PlanPriceDto
from src.core.enums import Currency
from src.telegram.tariff import current_offer, parse_term, saving, term_label, valid_terms


def term(days, rub):
    return PlanDurationDto(
        days=days, prices=[PlanPriceDto(currency=Currency.RUB, price=Decimal(rub))]
    )


def test_savings_are_display_only():
    plan = PlanDto(durations=[term(30, 199), term(90, 555), term(180, 999), term(365, 1799)])
    assert valid_terms(plan)
    assert [saving(plan, t) for t in plan.durations] == ["", " · −7%", " · −16%", " · −24%"]
    assert term_label(plan, plan.durations[1]) == "90 дней · 555 ₽ · −7%"
    assert term_label(plan, plan.durations[1], Decimal("499.50")) == "90 дней · 499,50 ₽ · −7%"
    assert plan.durations[1].get_price(Currency.RUB) == Decimal(555)
    assert saving(PlanDto(), term(90, 555)) == ""
    assert saving(plan, term(0, 10000)) == ""
    assert saving(plan, term(90, 600)) == ""


def test_new_duration_needs_real_price():
    assert parse_term("90 555,5", False) == (90, Decimal("555.5"))
    assert parse_term("3 0", True) == (3, Decimal(0))
    assert not valid_terms(PlanDto())
    assert not valid_terms(PlanDto(durations=[term(30, 0)]))
    assert not valid_terms(PlanDto(durations=[term(30, 199), term(30, 99)]))
    for raw in ("90", "90 0", "90 -2", "90 NaN", "-1 50", "0 50", "90 1.123", "90 555 0"):
        with pytest.raises(ValueError):
            parse_term(raw, False)


def test_stale_checkout():
    old = PlanDto(id=2, is_active=True, durations=[term(30, 199)])
    assert current_offer(old, old, 30)
    assert not current_offer(old, None, 30)
    assert not current_offer(old, old, 90)
    for fresh in [
        PlanDto(id=2, is_active=False, durations=[term(30, 199)]),
        PlanDto(id=2, is_active=True, durations=[term(30, 249)]),
    ]:
        assert not current_offer(old, fresh, 30)
