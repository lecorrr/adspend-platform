"""Figures in an answer: found in English or Ukrainian text, and matched against values.

A figure matches a value when it is the value as written or rounded to the digits it shows:
"530 660,29 грн", "530,660.29 UAH", "530,660 UAH" and "530.7 thousand" all match 530660.29, and
"1.4%" matches a ratio of 0.0137. Where a figure can be read two ways ("1,234" is 1234 in
English and 1.234 in Ukrainian), it matches either reading. Signs are not compared: "down by 5%"
and "-5%" say the same, and the words around a figure are beyond what code can check.

The eval graders use this to find the expected figures in an answer, and the assistant to find
the figures in its answer that its tools never returned.
"""

import json
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal

# Thousands are grouped with a space, a no-break space or a narrow one.
_SPACE = "[ \N{NO-BREAK SPACE}\N{NARROW NO-BREAK SPACE}\N{THIN SPACE}]"
_SCALES = {
    "тис": 1_000,
    "тисяч": 1_000,
    "тисяча": 1_000,
    "тисячі": 1_000,
    "thousand": 1_000,
    "k": 1_000,
    "млн": 1_000_000,
    "мільйон": 1_000_000,
    "мільйона": 1_000_000,
    "мільйонів": 1_000_000,
    "million": 1_000_000,
    "m": 1_000_000,
    "млрд": 1_000_000_000,
    "мільярд": 1_000_000_000,
    "мільярда": 1_000_000_000,
    "мільярдів": 1_000_000_000,
    "billion": 1_000_000_000,
    "bn": 1_000_000_000,
}
_FIGURE = re.compile(
    rf"""
    # Not the middle of a word or number, nor the second part of a date such as 2026-11.
    (?<![\w.,])(?<![\w.,][\-\N{{MINUS SIGN}}])
    (?P<body>
        \d{{1,3}}(?:{_SPACE}\d{{3}})+(?:[.,]\d+)?
      | \d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?
      | \d{{1,3}}(?:\.\d{{3}})+(?:,\d+)?
      | \d+(?:[.,]\d+)?
    )
    (?!\d)
    (?:
        (?P<percent>{_SPACE}?%)
      | (?P<scale>{_SPACE}?(?:{"|".join(sorted(_SCALES, key=len, reverse=True))})(?!\w)\.?)
    )?
    """,
    re.VERBOSE | re.IGNORECASE,
)
# 2026-11-23 and 23.11.2026 hold three numbers each, not a negative one or a decimal one.
_DATE = re.compile(
    r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)|(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)"
)
# Below this, a whole number is more likely a day, a count or a rank than a figure from the data.
_SMALL = 100
_YEARS = range(2000, 2101)
# Pairs grow with the square of the numbers; past this many only the numbers themselves count.
_MAX_PAIRED = 250


@dataclass(frozen=True, slots=True)
class Reading:
    """One value a figure can stand for, and how far from it the true value may be."""

    value: Decimal
    tolerance: Decimal

    def matches(self, value: Decimal) -> bool:
        return abs(abs(value) - self.value) <= self.tolerance


@dataclass(frozen=True, slots=True)
class Figure:
    text: str
    readings: tuple[Reading, ...]
    percent: bool
    whole: bool

    def matches(self, value: Decimal) -> bool:
        return any(reading.matches(value) for reading in self.readings)

    @property
    def significant(self) -> bool:
        """Worth checking against the data: not a year, a day, a count or a rank."""
        if self.percent or not self.whole:
            return True
        value = self.readings[0].value
        return value >= _SMALL and int(value) not in _YEARS


def figures(text: str) -> tuple[Figure, ...]:
    return tuple(_figure(match) for match in _FIGURE.finditer(_DATE.sub(_date_parts, text)))


def mentions(text: str, value: Decimal) -> bool:
    """Whether the text states the value, as written or rounded to the digits it shows."""
    return any(figure.matches(value) for figure in figures(text))


def unsupported(answer: str, sources: Iterable[object]) -> tuple[str, ...]:
    """The figures in the answer that are neither in the sources nor simple arithmetic on two
    values of the same kind there: a difference, a sum, a ratio or a change in per cent of two
    amounts, two counts or two ratios.

    Sources are tool results, the question and anything else the answer may draw on. In results
    a value's kind comes from its key (spend_uah is an amount, clicks a count); numbers in plain
    text count as themselves only.
    """
    kinds: dict[str, set[Decimal]] = defaultdict(set)
    for kind, value in _values(list(sources), "text"):
        kinds[kind].add(value)
    candidates = {value for values in kinds.values() for value in values}
    for kind, values in kinds.items():
        if kind != "text" and len(values) <= _MAX_PAIRED:
            candidates.update(_derived(sorted(values)))
    return tuple(
        figure.text
        for figure in figures(answer)
        if figure.significant and not any(figure.matches(value) for value in candidates)
    )


def _derived(values: list[Decimal]) -> Iterator[Decimal]:
    for i, a in enumerate(values):
        for b in values[i + 1 :]:
            yield b - a
            yield a + b
            if a:
                yield b / a
                yield b / a - 1
            if b:
                yield a / b
                yield 1 - a / b


def _kind(key: str, inherited: str) -> str:
    if key.endswith("_uah"):
        return "amount"
    if key in _COUNTS:
        return "count"
    if key in _RATIOS:
        return "ratio"
    return inherited if inherited != "text" else "other"


_COUNTS = frozenset({"impressions", "clicks", "conversions"})
_RATIOS = frozenset({"ctr", "roas", "pacing"})


def _values(source: object, kind: str) -> Iterator[tuple[str, Decimal]]:
    if isinstance(source, bool) or source is None:
        return
    if isinstance(source, int | float | Decimal):
        yield kind, abs(Decimal(str(source)))
    elif isinstance(source, str):
        if kind != "text" and _NUMBER.fullmatch(source):
            yield kind, abs(Decimal(source))
            return
        for figure in figures(source):
            yield from (("text", reading.value) for reading in figure.readings)
    elif isinstance(source, dict):
        for key, value in source.items():
            yield from _values(value, _kind(str(key), kind))
    elif isinstance(source, list | tuple):
        for item in source:
            yield from _values(item, kind)
    else:
        yield from _values(json.dumps(source, default=str), "text")


# A number written by a program: an amount serialized as a string, such as "530660.29".
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def _figure(match: re.Match[str]) -> Figure:
    interpretations = _interpretations(match["body"])
    percent = match["percent"] is not None
    scale = _scale(match["scale"])
    readings = tuple(_reading(digits, places, percent, scale) for digits, places in interpretations)
    whole = scale == 1 and all(places == 0 for _, places in interpretations)
    return Figure(text=match.group(0).strip(), readings=readings, percent=percent, whole=whole)


def _interpretations(body: str) -> tuple[tuple[str, int], ...]:
    """The ways to read the digits: each as plain digits with a point, and its decimal places."""
    compact = re.sub(_SPACE, "", body)
    if compact != body:
        # Spaces only ever group thousands.
        return (_decimal(compact.replace(",", ".")),)
    if "," in body and "." in body:
        # Whichever comes last separates the decimals.
        last, other = (".", ",") if body.rfind(".") > body.rfind(",") else (",", ".")
        return (_decimal(body.replace(other, "").replace(last, ".")),)
    separator = "," if "," in body else "." if "." in body else ""
    return _one_separator(body, separator) if separator else ((body, 0),)


def _one_separator(body: str, separator: str) -> tuple[tuple[str, int], ...]:
    whole, _, rest = body.rpartition(separator)
    if body.count(separator) > 1:
        return ((body.replace(separator, ""), 0),)
    if len(rest) == 3 and len(whole) <= 3 and whole != "0":
        # 1,234 or 1.234: a thousands separator or a decimal one.
        return ((whole + rest, 0), (f"{whole}.{rest}", 3))
    return ((f"{whole}.{rest}", len(rest)),)


def _decimal(digits: str) -> tuple[str, int]:
    whole, point, rest = digits.partition(".")
    return (digits, len(rest)) if point else (whole, 0)


def _reading(digits: str, places: int, percent: bool, scale: int) -> Reading:
    value = Decimal(digits)
    tolerance = Decimal(5) / Decimal(10) ** (places + 1)
    if percent:
        return Reading(value / 100, tolerance / 100)
    return Reading(value * scale, tolerance * scale)


def _scale(word: str | None) -> int:
    if word is None:
        return 1
    return _SCALES[re.sub(f"{_SPACE}|\\.", "", word).lower()]


def _date_parts(match: re.Match[str]) -> str:
    return " ".join(part for part in match.groups() if part is not None)
