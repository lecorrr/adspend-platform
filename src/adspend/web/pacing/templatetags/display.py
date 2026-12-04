"""How the pages show values: hryvnias with thousands separated, pacing and fees in per cent,
and statuses as words."""

from decimal import ROUND_HALF_EVEN, Decimal

from django import template

register = template.Library()

# What a missing amount shows: no budget, so no expected spend and no pacing.
_MISSING = "-"


@register.filter
def uah(value: Decimal | None) -> str:
    """Whole hryvnias with thin-space thousands: "48 043"."""
    if value is None:
        return _MISSING
    whole = value.quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    return f"{whole:,}".replace(",", "\N{THIN SPACE}")


@register.filter
def kopecks(value: Decimal | None) -> str:
    """Hryvnias and kopecks with thin-space thousands: "48 043.05"."""
    if value is None:
        return _MISSING
    return f"{value.quantize(Decimal('0.01')):,}".replace(",", "\N{THIN SPACE}")


@register.filter
def percent(value: Decimal | None) -> str:
    """A ratio as a percentage with one decimal: 1.146 is "114.6 %"."""
    if value is None:
        return _MISSING
    return f"{(value * 100).quantize(Decimal('0.1'), rounding=ROUND_HALF_EVEN)}\N{NO-BREAK SPACE}%"


@register.filter
def share(value: Decimal | None) -> str:
    """A share already in per cent, without trailing zeros: 12.50 is "12.5 %"."""
    if value is None:
        return _MISSING
    return f"{value.normalize():f}\N{NO-BREAK SPACE}%"


@register.filter
def label(value: str) -> str:
    """A stored value such as "on_track" as words: "on track"."""
    return value.replace("_", " ")
