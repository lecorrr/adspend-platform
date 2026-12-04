"""The assistant's loop: the model asks for tools, code runs them, until the model answers or a
limit stops it.

Code owns the control flow: which tools exist, how many turns, tool calls and tokens a question
may take, how long it may run, and when it is over. The model owns the language. Every turn is
kept for the trace, and the figures of the reply are checked against what the tools returned.
"""

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

import anyio

from adspend.assistant.figures import unsupported
from adspend.assistant.prompt import ANSWER, ANSWER_TOOL, PROMPT_VERSION, system_prompt
from adspend.assistant.types import (
    AnswerStatus,
    Json,
    Model,
    Reply,
    Toolbox,
    ToolCall,
    ToolResult,
    Turn,
    Usage,
)
from adspend.core.errors import ConfigError

log = logging.getLogger(__name__)

# A reply longer than this is cut: a page of text is already more than a question needs.
MAX_REPLY_CHARS = 6000


@dataclass(frozen=True, slots=True)
class Limits:
    steps: int = 6
    tool_calls: int = 12
    # Summed over the turns: each turn sends the whole conversation again.
    input_tokens: int = 150_000
    seconds: float = 45.0


@dataclass(frozen=True, slots=True)
class Step:
    """One turn of the model and the tools it called."""

    ms: int
    usage: Usage
    finish: str
    calls: tuple[ToolCall, ...]
    results: tuple[ToolResult, ...]


@dataclass(frozen=True, slots=True)
class Answer:
    status: AnswerStatus
    text: str
    model: str
    prompt_version: str
    steps: tuple[Step, ...]
    usage: Usage
    ms: int
    # Figures in the reply that are neither in the tool results nor simple arithmetic on them.
    unsupported: tuple[str, ...] = ()
    # Why there is no reply from the model, when there is none.
    stopped: str = ""

    @property
    def results(self) -> tuple[ToolResult, ...]:
        return tuple(result for step in self.steps for result in step.results)


async def ask(
    question: str,
    *,
    model: Model,
    toolbox: Toolbox,
    today: date,
    history: Sequence[Turn] = (),
    limits: Limits | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Answer:
    """Answers one question from the data the toolbox reaches.

    The model's and the tools' own failures (a refused key, a quota, a server that is down) are
    raised as ConnectorError; a failing tool call is not, since the model can read its error and
    try again.
    """
    limits = limits or Limits()
    started = clock()
    specs = await toolbox.specs()
    names = {spec.name for spec in specs}
    if ANSWER in names:
        raise ConfigError(f"a data tool may not be called {ANSWER!r}: that name ends a turn")
    chat = model.chat(system_prompt(today), (*specs, ANSWER_TOOL), history, question)
    run = _Run(question, history, today, model.name, started, clock)
    results: tuple[ToolResult, ...] = ()
    with anyio.move_on_after(limits.seconds):
        for _ in range(limits.steps):
            turn_started = clock()
            reply = await chat.step(results)
            outcome = await run.turn(reply, turn_started, toolbox, names, limits)
            if isinstance(outcome, Answer):
                return outcome
            results = outcome
            if run.usage.input_tokens > limits.input_tokens:
                return run.stop(f"the question used more than {limits.input_tokens} input tokens")
        return run.stop(f"no reply after {limits.steps} turns of the model")
    return run.stop(f"no reply within {limits.seconds:g} seconds")


class _Run:
    """The state of one question: its turns so far, and how to end it."""

    def __init__(
        self,
        question: str,
        history: Sequence[Turn],
        today: date,
        model: str,
        started: float,
        clock: Callable[[], float],
    ) -> None:
        self._sources: list[object] = [question, today.isoformat()]
        self._sources += [text for turn in history for text in (turn.question, turn.answer)]
        self._model = model
        self._started = started
        self._clock = clock
        self._calls = 0
        self.steps: list[Step] = []
        self.usage = Usage()

    async def turn(
        self, reply: Reply, started: float, toolbox: Toolbox, names: set[str], limits: Limits
    ) -> "Answer | tuple[ToolResult, ...]":
        """The answer, when this turn ends the question; otherwise the results to send back."""
        self.usage += reply.usage
        if not reply.calls:
            self._record(reply, (), started)
            finish = f" (it stopped with {reply.finish})" if reply.finish else ""
            return self.stop(f"the model replied without calling {ANSWER}{finish}")
        if len(reply.calls) == 1 and reply.calls[0].name == ANSWER:
            answer, problem = _answer(reply.calls[0])
            if answer is not None:
                self._record(reply, (), started)
                return self._finish(*answer)
            refused = (_refused(reply.calls[0], problem),)
            self._record(reply, refused, started)
            return refused
        results = tuple([await self._run(call, toolbox, names, limits) for call in reply.calls])
        self._sources += [result.content for result in results if result.ok]
        self._record(reply, results, started)
        return results

    def stop(self, reason: str) -> Answer:
        log.info("no reply: %s", reason)
        return self._answer(AnswerStatus.INCOMPLETE, "", stopped=reason)

    async def _run(
        self, call: ToolCall, toolbox: Toolbox, names: set[str], limits: Limits
    ) -> ToolResult:
        if call.name == ANSWER:
            return _refused(call, "not taken: call answer on its own, after reading the results")
        if call.name not in names:
            return _refused(call, f"there is no tool {call.name!r}")
        if self._calls >= limits.tool_calls:
            return _refused(call, f"not run: a question may call tools {limits.tool_calls} times")
        self._calls += 1
        return await toolbox.call(call)

    def _record(self, reply: Reply, results: tuple[ToolResult, ...], started: float) -> None:
        ms = _ms(self._clock() - started)
        self.steps.append(Step(ms, reply.usage, reply.finish, reply.calls, results))
        log.debug("turn %d: %s in %d ms", len(self.steps), [c.name for c in reply.calls], ms)

    def _finish(self, status: AnswerStatus, text: str) -> Answer:
        return self._answer(status, text, unsupported(text, self._sources))

    def _answer(
        self,
        status: AnswerStatus,
        text: str,
        figures: tuple[str, ...] = (),
        stopped: str = "",
    ) -> Answer:
        return Answer(
            status=status,
            text=text,
            model=self._model,
            prompt_version=PROMPT_VERSION,
            steps=tuple(self.steps),
            usage=self.usage,
            ms=_ms(self._clock() - self._started),
            unsupported=figures,
            stopped=stopped,
        )


def _answer(call: ToolCall) -> tuple[tuple[AnswerStatus, str] | None, str]:
    status, text = call.arguments.get("status"), call.arguments.get("text")
    allowed = [s.value for s in AnswerStatus.from_model()]
    if status not in allowed:
        return None, f"status must be one of {', '.join(allowed)}, not {status!r}"
    if not isinstance(text, str) or not text.strip():
        return None, "text must be the reply, and not empty"
    reply = text.strip()
    if len(reply) > MAX_REPLY_CHARS:
        reply = reply[:MAX_REPLY_CHARS].rstrip() + "…"
    return (AnswerStatus(status), reply), ""


def _refused(call: ToolCall, problem: str) -> ToolResult:
    content: Json = problem
    return ToolResult(call=call, ok=False, content=content)


def _ms(seconds: float) -> int:
    return round(seconds * 1000)
