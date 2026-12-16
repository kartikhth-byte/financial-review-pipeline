"""Explicit display precision shared by calculation tools and answer checks."""
from decimal import Decimal, ROUND_HALF_UP


def two_decimal_places(value):
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError('display value must be finite')
    return format(number.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), '.2f')
