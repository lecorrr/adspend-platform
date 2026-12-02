"""Money as integer micros, one millionth of a currency unit, the way Google Ads reports cost.

Integers add up exactly across platforms and days; floats would drift.
"""

from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

MICROS_PER_UNIT = 1_000_000


def to_micros(amount: str | Decimal | int) -> int:
    """An amount in currency units as micros, rounded half to even.

    Strings are parsed exactly, so "0.1" is 100000 micros. Floats are not accepted on purpose:
    the connectors decode JSON numbers as Decimal so nothing passes through binary floating point.
    """
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(amount)
    except InvalidOperation as e:
        raise ValueError(f"not an amount: {amount!r}") from e
    if not value.is_finite():
        raise ValueError(f"not a finite amount: {amount!r}")
    return int((value * MICROS_PER_UNIT).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def from_micros(micros: int) -> Decimal:
    return Decimal(micros) / MICROS_PER_UNIT
