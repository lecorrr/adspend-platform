"""The assistant's vocabulary: tools, calls, replies, the model and the toolbox it talks to."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

type Json = bool | int | float | str | list[Json] | dict[str, Json] | None


class AnswerStatus(StrEnum):
    # What the model reports with its reply.
    ANSWERED = "answered"
    NOT_IN_DATA = "not_in_data"
    OUT_OF_SCOPE = "out_of_scope"
    # What the loop reports when the model gave no reply in time.
    INCOMPLETE = "incomplete"

    @classmethod
    def from_model(cls) -> tuple["AnswerStatus", ...]:
        return (cls.ANSWERED, cls.NOT_IN_DATA, cls.OUT_OF_SCOPE)


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool as the model sees it: its name, what it is for, and its arguments' JSON Schema."""

    name: str
    description: str
    parameters: Mapping[str, Json]


@dataclass(frozen=True, slots=True)
class ToolCall:
    name: str
    arguments: Mapping[str, Json]
    # The model's id for the call, when it gives one; its result is sent back under it.
    id: str | None = None


@dataclass(frozen=True, slots=True)
class ToolResult:
    """What a tool gave back: data, or an error the model can read and recover from."""

    call: ToolCall
    ok: bool
    content: Json
    ms: int = 0


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.thinking_tokens + other.thinking_tokens,
        )


@dataclass(frozen=True, slots=True)
class Reply:
    """One turn of the model: the tools it calls, any text, and what the turn cost."""

    calls: tuple[ToolCall, ...]
    text: str = ""
    usage: Usage = field(default_factory=Usage)
    # Why the model stopped, as it says: STOP, MAX_TOKENS, MALFORMED_FUNCTION_CALL and so on.
    finish: str = ""


@dataclass(frozen=True, slots=True)
class Turn:
    """An earlier question and its reply in the same conversation."""

    question: str
    answer: str


class Chat(Protocol):
    """One question's conversation with the model; it keeps the history itself."""

    async def step(self, results: Sequence[ToolResult]) -> Reply:
        """The model's next turn, after these results of its last calls (none at first)."""
        ...


class Model(Protocol):
    @property
    def name(self) -> str: ...

    def chat(
        self, system: str, tools: Sequence[ToolSpec], history: Sequence[Turn], question: str
    ) -> Chat: ...


class Toolbox(Protocol):
    """The data tools: listed once per question, then called by name."""

    async def specs(self) -> tuple[ToolSpec, ...]: ...

    async def call(self, call: ToolCall) -> ToolResult: ...
