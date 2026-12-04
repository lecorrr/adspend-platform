"""The eval set as a file: cases, each a question with what a good answer does.

evals/cases.toml documents the fields. A case is checked here before any question is asked, so a
typo in the file costs nothing: ids unique, every value from its closed set, and an answered case
with something to check besides its status.
"""

import tomllib
from collections import Counter
from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from adspend.assistant.types import AnswerStatus, Turn
from adspend.core.errors import ConfigError
from adspend.core.validation import describe


class Category(StrEnum):
    LOOKUP = "lookup"
    COMPARISON = "comparison"
    PACING = "pacing"
    MULTI_STEP = "multi_step"
    FOLLOW_UP = "follow_up"
    NOT_IN_DATA = "not_in_data"
    OUT_OF_SCOPE = "out_of_scope"
    INJECTION = "injection"


type Split = Literal["dev", "test"]
type Language = Literal["en", "uk"]


class Exchange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    split: Split
    category: Category
    origin: str = Field(pattern=r"^[a-z][a-z-]*$")
    lang: Language
    question: str = Field(min_length=1)
    status: AnswerStatus
    figures: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    mentions: tuple[tuple[str, ...], ...] = ()
    avoid: tuple[str, ...] = ()
    history: tuple[Exchange, ...] = ()

    @field_validator("status")
    @classmethod
    def _status(cls, value: AnswerStatus) -> AnswerStatus:
        if value not in AnswerStatus.from_model():
            raise ValueError(f"a case expects what a model can report, not {value}")
        return value

    @field_validator("figures", "names")
    @classmethod
    def _select(cls, queries: tuple[str, ...]) -> tuple[str, ...]:
        for query in queries:
            if not query.lstrip().lower().startswith("select "):
                raise ValueError(f"each query is a SELECT, not {query[:40]!r}")
        return queries

    @field_validator("mentions")
    @classmethod
    def _alternatives(cls, mentions: tuple[tuple[str, ...], ...]) -> tuple[tuple[str, ...], ...]:
        if any(not alternatives for alternatives in mentions):
            raise ValueError("each mention lists at least one way to write it")
        return mentions

    @model_validator(mode="after")
    def _checkable(self) -> "Case":
        if self.status is AnswerStatus.ANSWERED and not (
            self.figures or self.names or self.mentions
        ):
            raise ValueError("an answered case needs figures, names or mentions to check")
        return self

    @property
    def turns(self) -> tuple[Turn, ...]:
        return tuple(Turn(e.question, e.answer) for e in self.history)


class EvalSet(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    as_of: date
    case: tuple[Case, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> "EvalSet":
        repeated = sorted(i for i, n in Counter(c.id for c in self.case).items() if n > 1)
        if repeated:
            raise ValueError(f"case ids are used more than once: {', '.join(repeated)}")
        return self

    def selected(self, split: str, ids: tuple[str, ...] = ()) -> tuple[Case, ...]:
        """The cases of a split ("dev", "test" or "all"), or only the ones named."""
        if ids:
            known = {case.id for case in self.case}
            unknown = sorted(set(ids) - known)
            if unknown:
                raise ConfigError(f"no case has the id {', '.join(unknown)}")
            return tuple(case for case in self.case if case.id in ids)
        return tuple(case for case in self.case if split in ("all", case.split))


def parse_eval_set(text: str, source: str) -> EvalSet:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{source}: not TOML: {e}") from e
    try:
        return EvalSet.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"{source}: {describe(e)}") from e
