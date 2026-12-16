from datetime import date
from decimal import Decimal as D

import pytest

from payment_schedule.engine import (
    DayCount,
    Loan,
    LoanError,
    build_schedule,
    level_payment,
    payoff_quote,
)

START = date(2025, 1, 15)


def loan(amount="10000.00", apr="6", term=36, start=START, day_count=DayCount.THIRTY_360) -> Loan:
    return Loan(D(amount), D(apr), term, start, day_count)


# ---------------------------------------------------------------- known values


@pytest.mark.parametrize(
    "amount, apr, term, expected",
    [
        ("10000.00", "6", 36, "304.22"),  # textbook auto loan
        ("200000.00", "6.5", 360, "1264.14"),  # textbook 30-year mortgage
        ("5000.00", "19.99", 24, "254.46"),  # exact 254.4546 -> rounds UP, half-up would say .45
    ],
)
def test_level_payment_matches_reference_tables(amount, apr, term, expected):
    assert build_schedule(loan(amount, apr, term)).regular_payment == D(expected)


# ---------------------------------------------------------------- rounding


@pytest.mark.parametrize(
    "amount, apr, term",
    [
        ("10000.00", "6", 36),
        ("200000.00", "6.5", 360),
        ("999.99", "17.3", 7),
        ("0.01", "0", 1),
        ("10000000.00", "5", 600),
        ("10000.00", "20", 360),  # needs the one-cent step-down
        ("1234.56", "0.0001", 13),
    ],
)
def test_every_cent_is_accounted_for(amount, apr, term):
    s = build_schedule(loan(amount, apr, term))
    rows = s.installments
    assert len(rows) == term
    assert rows[-1].balance == D("0.00")
    assert sum(r.principal for r in rows) == D(amount)
    assert s.total_paid == D(amount) + s.total_interest
    for r in rows:
        assert r.payment == r.interest + r.principal
        # every money field is whole cents, so it can be shown on a statement as-is
        for v in (r.payment, r.interest, r.principal, r.balance):
            assert v == v.quantize(D("0.01"))


def test_payment_is_rounded_up_so_final_payment_is_never_larger():
    s = build_schedule(loan("200000.00", "6.5", 360))
    assert s.final_payment <= s.regular_payment
    # Exact payment is 1264.136..., so each period overpays < 1 cent. That extra principal
    # also stops accruing interest, so the savings compound: bound = 0.01 * ((1+r)^n - 1) / r.
    r = D("6.5") / 1200
    bound = D("0.01") * ((1 + r) ** 360 - 1) / r  # ~= 11.06
    assert s.regular_payment == D("1264.14")
    assert s.final_payment == D("1259.56")
    assert s.regular_payment - s.final_payment < bound


def test_interest_rounds_half_up():
    # 30/360 at 12% APR -> 1% per month. 0.50 * 1% = 0.005 -> must round to 0.01, not 0.00 (banker's)
    s = build_schedule(loan("1.50", "12", 2))
    assert s.installments[0].interest == D("0.02")  # 1.50 * 0.01 = 0.015 -> 0.02
    assert s.installments[1].interest == D("0.01")  # 0.74 * 0.01 = 0.0074 -> 0.01


def test_level_payment_uses_high_precision_before_rounding():
    # (1+r)^-600 at 100% APR is ~1e-36; float math would quietly lose it
    assert level_payment(D("10000000.00"), D("100") / 100 / 12, 600) == D("833333.34")


def test_step_down_when_rounding_up_would_retire_the_loan_early():
    # 20% over 30 years: one cent of payment moves the final balance by ~$230. Rounding up
    # pays the loan off early, so the engine steps down a cent and the final payment grows.
    s = build_schedule(loan("10000.00", "20", 360, date(2024, 1, 1)))
    assert s.regular_payment == D("167.10")  # exact 167.1018... rounds up to 167.11, then steps down
    assert len(s.installments) == 360
    assert s.regular_payment < s.final_payment <= 2 * s.regular_payment


def test_balloon_final_payment_is_refused():
    # 20% over 40 years: stepping down one cent would make the final payment ~$1,272
    # against a regular $166.72. That is a balloon: refuse instead of surprising anyone.
    with pytest.raises(LoanError, match="balloon"):
        build_schedule(loan("10000.00", "20", 480, date(2024, 1, 1)))


def test_near_interest_only_loan_has_no_cent_precise_schedule():
    # 10M at 100% APR over 50 years: interest is 833,333.33/mo and the exact payment is only
    # ~1e-12 dollars more. 833,333.34 pays it off early; 833,333.33 never reduces the balance.
    with pytest.raises(LoanError, match="negative amortization"):
        build_schedule(loan("10000000.00", "100", 600))


def test_tiny_loan_on_long_term_is_rejected_not_silently_shortened():
    # $1 over 360 months at 0% is $0.0028/mo -> rounds up to $0.01 -> done in 100 months
    with pytest.raises(LoanError, match="too small"):
        build_schedule(loan("1.00", "0", 360))


# ---------------------------------------------------------------- 0% APR


def test_zero_apr_charges_no_interest_anywhere():
    s = build_schedule(loan("12000.00", "0", 12))
    assert s.total_interest == D("0.00")
    assert s.total_paid == D("12000.00")
    assert {r.payment for r in s.installments} == {D("1000.00")}


def test_zero_apr_uneven_split_puts_remainder_on_final_payment():
    s = build_schedule(loan("1000.00", "0", 3))
    assert [r.payment for r in s.installments] == [D("333.34"), D("333.34"), D("333.32")]


def test_zero_apr_is_not_a_division_by_zero():
    # the annuity formula divides by (1 - (1+r)^-n), which is 0 when r == 0
    assert level_payment(D("100.00"), D("0"), 4) == D("25.00")


def test_zero_apr_with_actual_365_still_charges_nothing():
    s = build_schedule(loan("1000.00", "0", 12, start=date(2024, 1, 31), day_count=DayCount.ACTUAL_365))
    assert s.total_interest == D("0.00")


# ---------------------------------------------------------------- early payoff


def test_payoff_before_first_payment_is_the_principal_and_saves_all_interest():
    s = build_schedule(loan())
    q = payoff_quote(s, 0)
    assert q.payoff_amount == D("10000.00")
    assert q.interest_saved == s.total_interest
    assert q.payments_skipped == 36


def test_payoff_midway_is_remaining_balance_with_no_penalty():
    s = build_schedule(loan())
    q = payoff_quote(s, 12)
    assert q.payoff_amount == s.installments[11].balance
    assert q.payments_skipped == 24
    # paid-so-far + payoff == principal + interest actually charged. No extra line items.
    paid_so_far = sum(r.payment for r in s.installments[:12])
    interest_charged = sum(r.interest for r in s.installments[:12])
    assert paid_so_far + q.payoff_amount == D("10000.00") + interest_charged
    assert interest_charged + q.interest_saved == s.total_interest


def test_payoff_after_last_payment_is_zero():
    s = build_schedule(loan())
    q = payoff_quote(s, 36)
    assert q.payoff_amount == D("0.00")
    assert q.interest_saved == D("0.00")
    assert q.payments_skipped == 0


def test_earlier_payoff_always_saves_more_interest():
    s = build_schedule(loan())
    saved = [payoff_quote(s, k).interest_saved for k in range(37)]
    assert saved == sorted(saved, reverse=True)


@pytest.mark.parametrize("after", [-1, 37])
def test_payoff_out_of_range(after):
    with pytest.raises(LoanError):
        payoff_quote(build_schedule(loan()), after)


# ---------------------------------------------------------------- leap years / day count


def test_30_360_february_costs_the_same_in_leap_and_common_years():
    leap = build_schedule(loan(start=date(2024, 1, 15)))  # first period spans Feb 2024? no: Jan15->Feb15
    common = build_schedule(loan(start=date(2023, 1, 15)))
    assert [r.interest for r in leap.installments] == [r.interest for r in common.installments]


def test_actual_365_leap_february_has_one_more_day_of_interest():
    # Period 1 runs Feb 1 -> Mar 1: 29 days in 2024, 28 days in 2023
    leap = build_schedule(loan("36500.00", "10", 12, date(2024, 2, 1), DayCount.ACTUAL_365))
    common = build_schedule(loan("36500.00", "10", 12, date(2023, 2, 1), DayCount.ACTUAL_365))
    # 36500 * 10% / 365 = exactly 10.00 per day
    assert leap.installments[0].interest == D("290.00")
    assert common.installments[0].interest == D("280.00")


def test_actual_365_still_amortizes_to_exactly_zero():
    s = build_schedule(loan("25000.00", "8.9", 60, date(2024, 1, 31), DayCount.ACTUAL_365))
    assert s.installments[-1].balance == D("0.00")
    assert s.total_paid == D("25000.00") + s.total_interest


def test_negative_amortization_is_refused():
    # 100% APR over 600 months: payment barely exceeds a 30-day month's interest,
    # so a 31-day month under actual/365 costs more than the payment.
    with pytest.raises(LoanError, match="negative amortization"):
        build_schedule(loan("10000.00", "100", 600, date(2024, 1, 1), DayCount.ACTUAL_365))


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"amount": "0"}, "greater than 0"),
        ({"amount": "-5.00"}, "greater than 0"),
        ({"amount": "100.005"}, "whole cents"),
        ({"amount": "10000000.01"}, "at most"),
        ({"apr": "-0.1"}, "apr"),
        ({"apr": "100.01"}, "apr"),
        ({"term": 0}, "term"),
        ({"term": 601}, "term"),
    ],
)
def test_invalid_loans_are_rejected(kwargs, message):
    with pytest.raises(LoanError, match=message):
        loan(**kwargs)


def test_floats_are_refused_at_the_engine_boundary():
    with pytest.raises(TypeError):
        Loan(10000.0, D("6"), 36, START)  # type: ignore[arg-type]
