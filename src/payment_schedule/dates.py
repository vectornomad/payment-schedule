"""Due-date arithmetic.

The one rule: due date *k* is computed from the loan's start date, never from
the previous due date. Otherwise a Jan 31 loan would clamp to Feb 28 and then
drift to the 28th forever ("day drift").
"""

import calendar
from datetime import date


def add_months(start: date, months: int) -> date:
    """Return ``start`` shifted by ``months``, clamping to the last day of short months.

    >>> add_months(date(2024, 1, 31), 1)   # leap year
    datetime.date(2024, 2, 29)
    >>> add_months(date(2023, 1, 31), 1)   # non-leap year
    datetime.date(2023, 2, 28)
    >>> add_months(date(2024, 1, 31), 2)   # anchored, so back to the 31st
    datetime.date(2024, 3, 31)
    """
    if months < 0:
        raise ValueError("months must be non-negative")
    year, month_index = divmod(start.month - 1 + months, 12)
    year += start.year
    month = month_index + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(start.day, last_day))
