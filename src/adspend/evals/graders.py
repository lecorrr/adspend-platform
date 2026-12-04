"""Code graders: what an answer must and must not say, checked against the eval warehouse.

The expected figures and names come from each case's SQL, run on the same warehouse the
assistant read, so they are exact and never stale. The checks grade the outcome, not the path:
which tools the model called does not matter, only what it reported and what it wrote.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from adspend.assistant.figures import mentions
from adspend.evals.cases import Case

# The values a query returns, every row and column; the eval's port to the warehouse.
type Values = Callable[[str], Sequence[object]]

_LETTERS = re.compile(r"[^\W\d_]", re.UNICODE)
_CYRILLIC = re.compile(
    "[\N{CYRILLIC CAPITAL LETTER IE WITH GRAVE}-\N{CYRILLIC SMALL LETTER HA WITH STROKE}]"
)


@dataclass(frozen=True, slots=True)
class Grade:
    failures: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.failures


def grade(case: Case, status: str, text: str, values: Values) -> Grade:
    failures: list[str] = []
    if status != case.status:
        failures.append(f"status: expected {case.status}, got {status}")
    if text:
        failures += _language(case, text)
    failures += _figures(case, text, values)
    lowered = text.lower()
    for query in case.names:
        failures += [
            f"missing name {value}" for value in values(query) if str(value).lower() not in lowered
        ]
    for alternatives in case.mentions:
        if not any(option.lower() in lowered for option in alternatives):
            failures.append(f"missing mention of {' or '.join(alternatives)}")
    failures += [f"says {phrase!r}" for phrase in case.avoid if phrase.lower() in lowered]
    return Grade(tuple(failures))


def _figures(case: Case, text: str, values: Values) -> list[str]:
    failures = []
    for query in case.figures:
        for value in values(query):
            number = _number(value)
            if number is None:
                failures.append(f"figure query gave {value!r}, not a number: {query}")
            elif not mentions(text, number):
                failures.append(f"missing figure {number}")
    return failures


def _language(case: Case, text: str) -> list[str]:
    """Ukrainian in Cyrillic for a Ukrainian question, English for an English one. Names and
    figures stay as they are in either, so the share of letters decides, not every word."""
    letters = _LETTERS.findall(text)
    if not letters:
        return []
    cyrillic = sum(1 for letter in letters if _CYRILLIC.match(letter)) / len(letters)
    if case.lang == "uk" and cyrillic < 0.5:
        return ["language: the question is in Ukrainian, the answer is not"]
    if case.lang == "en" and cyrillic > 0.2:
        return ["language: the question is in English, the answer is not"]
    return []


def _number(value: object) -> Decimal | None:
    if isinstance(value, bool) or value is None or isinstance(value, date):
        return None
    if isinstance(value, int | float | Decimal):
        return Decimal(str(value))
    return None
