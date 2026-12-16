from datetime import date

import pytest

from payment_schedule.dates import add_months


@pytest.mark.parametrize(
    "start, months, expected",
    [
        (date(2024, 1, 31), 1, date(2024, 2, 29)),  # leap year: Feb 29 exists
        (date(2023, 1, 31), 1, date(2023, 2, 28)),  # common year: clamp to 28
        (date(2024, 1, 31), 2, date(2024, 3, 31)),  # no drift: back to the 31st
        (date(2024, 1, 31), 3, date(2024, 4, 30)),
        (date(2024, 2, 29), 12, date(2025, 2, 28)),  # leap-day start, next year has no Feb 29
        (date(2024, 2, 29), 48, date(2028, 2, 29)),  # ...but four years later it does
        (date(2100, 1, 31), 1, date(2100, 2, 28)),  # 2100: divisible by 100, NOT a leap year
        (date(2000, 1, 31), 1, date(2000, 2, 29)),  # 2000: divisible by 400, IS a leap year
        (date(2024, 12, 15), 1, date(2025, 1, 15)),  # year rollover
        (date(2024, 5, 10), 0, date(2024, 5, 10)),
    ],
)
def test_add_months(start, months, expected):
    assert add_months(start, months) == expected


def test_month_end_start_never_drifts_over_a_long_term():
    days = {add_months(date(2024, 1, 31), k).day for k in range(1, 361)}
    # Every due date is the last day of its month (28, 29, 30 or 31), never stuck on 28.
    assert 31 in days and 30 in days and 29 in days


def test_negative_months_rejected():
    with pytest.raises(ValueError):
        add_months(date(2024, 1, 1), -1)
