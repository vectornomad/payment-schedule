"""Amortization engine: pure functions, no I/O, no web framework.

Everything a borrower pays is either principal or interest. There is no fee
field to hide things in; ``Schedule.fees`` exists only to state that it is zero.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from enum import Enum

from .dates import add_months
from .money import CENT, ZERO, ceil_cents, is_whole_cents, round_cents

MAX_PRINCIPAL = Decimal("10000000.00")
MAX_APR = Decimal("100")
MAX_TERM_MONTHS = 600
# Same line US Truth in Lending (Reg Z) draws for a "balloon payment": more than twice a
# regular payment. We never produce one; see build_schedule.
MAX_FINAL_TO_REGULAR_RATIO = Decimal("2")


class LoanError(ValueError):
    """The request describes a loan we refuse to schedule. Message is user-facing."""


class DayCount(str, Enum):
    """How interest for one period is measured.

    * ``30/360``: every month is 1/12 of a year. Interest = balance * APR / 12.
      February, leap or not, costs the same as July.
    * ``actual/365``: interest = balance * APR * days / 365, where days is the real
      gap between due dates. A leap-year February has 29 days, so it costs more.
    """

    THIRTY_360 = "30/360"
    ACTUAL_365 = "actual/365"


@dataclass(frozen=True)
class Loan:
    principal: Decimal
    apr_percent: Decimal  # 6.5 means 6.5% per year
    term_months: int
    start_date: date
    day_count: DayCount = DayCount.THIRTY_360

    def __post_init__(self) -> None:
        if not isinstance(self.principal, Decimal) or not isinstance(self.apr_percent, Decimal):
            raise TypeError("principal and apr_percent must be Decimal, never float")
        if self.principal <= 0:
            raise LoanError("amount must be greater than 0")
        if self.principal > MAX_PRINCIPAL:
            raise LoanError(f"amount must be at most {MAX_PRINCIPAL}")
        if not is_whole_cents(self.principal):
            raise LoanError("amount must be in whole cents (at most 2 decimal places)")
        if not (0 <= self.apr_percent <= MAX_APR):
            raise LoanError(f"apr must be between 0 and {MAX_APR}")
        if not (1 <= self.term_months <= MAX_TERM_MONTHS):
            raise LoanError(f"term must be between 1 and {MAX_TERM_MONTHS} months")

    @property
    def monthly_rate(self) -> Decimal:
        return self.apr_percent / 100 / 12


@dataclass(frozen=True)
class Installment:
    number: int
    due_date: date
    payment: Decimal
    interest: Decimal
    principal: Decimal
    balance: Decimal  # remaining principal *after* this payment


@dataclass(frozen=True)
class Schedule:
    loan: Loan
    regular_payment: Decimal
    installments: tuple[Installment, ...]
    fees: Decimal = field(default=ZERO)

    @property
    def total_interest(self) -> Decimal:
        return sum((i.interest for i in self.installments), ZERO)

    @property
    def total_paid(self) -> Decimal:
        return sum((i.payment for i in self.installments), ZERO)

    @property
    def final_payment(self) -> Decimal:
        return self.installments[-1].payment


@dataclass(frozen=True)
class PayoffQuote:
    after_payment: int  # 0 = pay off before the first installment
    payoff_amount: Decimal  # remaining principal; no prepayment penalty, ever
    interest_saved: Decimal  # scheduled interest that will never be charged
    payments_skipped: int


def level_payment(principal: Decimal, monthly_rate: Decimal, n: int) -> Decimal:
    """Standard annuity payment ``P*r / (1 - (1+r)^-n)``, rounded **up** to the cent.

    Rounding up means the final payment is never larger than the others.
    """
    with localcontext() as ctx:
        ctx.prec = 50  # plenty of headroom for (1+r)^600 before we round to cents
        if monthly_rate == 0:
            return ceil_cents(principal / n)
        raw = principal * monthly_rate / (1 - (1 + monthly_rate) ** -n)
    return ceil_cents(raw)


def _period_interest(loan: Loan, balance: Decimal, period_start: date, period_end: date) -> Decimal:
    if loan.day_count is DayCount.THIRTY_360:
        return round_cents(balance * loan.monthly_rate)
    days = (period_end - period_start).days  # 29 for a leap-year February
    return round_cents(balance * loan.apr_percent / 100 * days / 365)


class _PaidOffEarly(Exception):
    """Internal: this payment retires the loan before the last period. Try one cent less."""


# How far below the rounded-up payment we will search. In practice 1-2 cents is enough;
# the cap only stops a pathological loan from looping for long before we refuse it.
_MAX_STEP_DOWN_CENTS = 100


def build_schedule(loan: Loan) -> Schedule:
    """Build the schedule, choosing the level payment like this:

    1. Round the exact annuity payment **up** to the cent (final payment <= the others).
    2. If cent-rounding drift, compounded over the term, would retire the loan early,
       step the payment down one cent at a time. The final payment can then be larger
       than the others; ``Schedule.final_payment`` says so.
    3. Refuse if the final payment would be a balloon (> 2x the regular payment), or if no
       whole-cent payment both covers interest and lasts the full term.

    Why this can happen: one cent of payment shifts the final balance by roughly
    ``((1+r)^n - 1) / r`` cents. At 20% APR over 40 years that is ~$1,670 per cent, so
    no level whole-cent payment lands cleanly. See README, "Numerical conditioning".
    """
    payment = level_payment(loan.principal, loan.monthly_rate, loan.term_months)
    for _ in range(_MAX_STEP_DOWN_CENTS + 1):
        if payment <= 0:
            break
        try:
            rows = _simulate(loan, payment)
        except _PaidOffEarly:
            payment -= CENT
            continue
        schedule = Schedule(loan=loan, regular_payment=payment, installments=rows)
        _check_invariants(schedule)
        if schedule.final_payment > payment * MAX_FINAL_TO_REGULAR_RATIO:
            raise LoanError(
                f"final payment would be {schedule.final_payment} against a regular payment of "
                f"{payment}: a balloon payment. This rate is too high for a "
                f"{loan.term_months}-month term to amortize evenly in whole cents; shorten the term."
            )
        return schedule

    raise LoanError(
        f"amount is too small for a {loan.term_months}-month term: no whole-cent payment "
        "lasts the full term without paying the loan off early"
    )


def _simulate(loan: Loan, payment: Decimal) -> tuple[Installment, ...]:
    balance = loan.principal
    previous_due = loan.start_date
    rows: list[Installment] = []

    for k in range(1, loan.term_months + 1):
        due = add_months(loan.start_date, k)
        interest = _period_interest(loan, balance, previous_due, due)
        is_last = k == loan.term_months

        # The last payment absorbs every leftover cent so the balance lands on exactly 0.
        this_payment = balance + interest if is_last else payment
        principal_part = this_payment - interest

        if not is_last and principal_part <= 0:
            raise LoanError(
                f"payment of {payment} does not cover interest of {interest} in period {k}; "
                "the balance would grow (negative amortization)"
            )
        if not is_last and principal_part >= balance:
            raise _PaidOffEarly

        balance -= principal_part
        rows.append(Installment(k, due, this_payment, interest, principal_part, balance))
        previous_due = due

    return tuple(rows)


def _check_invariants(schedule: Schedule) -> None:
    """Cheap self-audit. If any of these ever fire, the bug is ours, not the caller's."""
    # Real raises, not ``assert``: asserts vanish under ``python -O``.
    rows = schedule.installments
    checks = {
        "balance must end at exactly zero": rows[-1].balance == ZERO,
        "principal must sum exactly": sum((r.principal for r in rows), ZERO) == schedule.loan.principal,
        "no money unaccounted for": schedule.total_paid == schedule.loan.principal + schedule.total_interest,
        "each payment fully itemized": all(r.payment == r.interest + r.principal for r in rows),
    }
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        raise RuntimeError(f"schedule invariant violated: {failed}")


def payoff_quote(schedule: Schedule, after_payment: int) -> PayoffQuote:
    """What it costs to close the loan right after installment ``after_payment``.

    Payoff = remaining principal. Interest not yet accrued is simply never charged.
    """
    n = len(schedule.installments)
    if not (0 <= after_payment <= n):
        raise LoanError(f"after_payment must be between 0 and {n}")
    amount = schedule.loan.principal if after_payment == 0 else schedule.installments[after_payment - 1].balance
    remaining = schedule.installments[after_payment:]
    return PayoffQuote(
        after_payment=after_payment,
        payoff_amount=amount,
        interest_saved=sum((r.interest for r in remaining), ZERO),
        payments_skipped=len(remaining),
    )
