"""Money helpers. Every amount in this service is a ``Decimal`` in whole cents.

Floats are never used for money: ``0.1 + 0.2 != 0.3`` in binary floating point,
and those errors compound across hundreds of installments.
"""

from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def round_cents(value: Decimal) -> Decimal:
    """Round to the nearest cent, ties away from zero (what people expect on a statement)."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def ceil_cents(value: Decimal) -> Decimal:
    """Round *up* to the next cent. Used for the level payment, see README."""
    return value.quantize(CENT, rounding=ROUND_CEILING)


def is_whole_cents(value: Decimal) -> bool:
    return value == value.quantize(CENT)
